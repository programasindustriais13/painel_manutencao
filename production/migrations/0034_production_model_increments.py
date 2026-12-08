from django.core.validators import MinValueValidator
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("production", "0033_bandaoccurrence_delivery_prepared_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductionCavityCounterCursor",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("last_counter", models.PositiveIntegerField()),
                ("last_scada_ts", models.BigIntegerField()),
                ("last_model_key", models.CharField(default="unknown", max_length=100)),
                ("initialized_at", models.DateTimeField()),
                ("last_observed_at", models.DateTimeField()),
                ("cavity_config", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="production_counter_cursor", to="production.productioncavityconfig")),
            ],
            options={
                "verbose_name": "Cursor de produção da cavidade",
                "verbose_name_plural": "Cursores de produção das cavidades",
            },
        ),
        migrations.CreateModel(
            name="ProductionModelIncrement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("shift_started_at", models.DateTimeField(db_index=True)),
                ("observed_at", models.DateTimeField(db_index=True)),
                ("recorded_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("scada_ts", models.BigIntegerField()),
                ("counter_before", models.PositiveIntegerField()),
                ("counter_after", models.PositiveIntegerField()),
                ("quantity", models.PositiveIntegerField(validators=[MinValueValidator(1)])),
                ("model_key", models.CharField(max_length=100)),
                ("model_name", models.CharField(max_length=150)),
                ("source", models.CharField(choices=[("LOCAL", "Matriz instalada localmente"), ("SCADA", "Matriz identificada pelo SCADA"), ("UNKNOWN", "Modelo não informado"), ("TRANSITION", "Troca entre leituras")], max_length=12)),
                ("raw_matrix", models.CharField(blank=True, max_length=100)),
                ("cavity_config", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="model_increments", to="production.productioncavityconfig")),
                ("matrix_catalog", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="production.productionmatrixcatalog")),
                ("shift", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="production.productionshift")),
            ],
            options={
                "verbose_name": "Incremento de produção por modelo",
                "verbose_name_plural": "Incrementos de produção por modelo",
                "ordering": ["-observed_at", "-id"],
            },
        ),
        migrations.AddConstraint(
            model_name="productionmodelincrement",
            constraint=models.UniqueConstraint(fields=("cavity_config", "scada_ts"), name="uniq_prod_model_increment_cavity_ts"),
        ),
    ]

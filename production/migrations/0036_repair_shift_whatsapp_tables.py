"""Cria tabelas ignoradas pela 0035 antes de os modelos entrarem no ScadaRouter."""

from django.db import migrations


def create_missing_tables(apps, schema_editor):
    if schema_editor.connection.alias != "default":
        return

    config = apps.get_model("production", "ProductionShiftWhatsAppConfig")
    delivery = apps.get_model("production", "ProductionShiftWhatsAppDelivery")

    def existing_tables():
        return set(schema_editor.connection.introspection.table_names())

    # create_model também cria as tabelas intermediárias dos ManyToMany automáticos.
    for model in (config, delivery):
        if model._meta.db_table not in existing_tables():
            schema_editor.create_model(model)

    # Recupera um banco parcialmente migrado, no qual a tabela principal existe
    # mas uma das tabelas de destinatários não chegou a ser criada.
    for field in config._meta.local_many_to_many:
        through = field.remote_field.through
        if through._meta.auto_created and through._meta.db_table not in existing_tables():
            schema_editor.create_model(through)


class Migration(migrations.Migration):
    dependencies = [
        ("production", "0035_productionshiftwhatsappconfig_and_more"),
    ]

    operations = [
        migrations.RunPython(create_missing_tables, migrations.RunPython.noop),
    ]

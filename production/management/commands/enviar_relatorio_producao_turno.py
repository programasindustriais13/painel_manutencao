"""Tarefa periódica do relatório de produção por WhatsApp."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from production.shift_whatsapp import reconcile_deliveries, run_shift_report


class Command(BaseCommand):
    help = "Envia o resumo do turno encerrado quando chegar o horário configurado."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Mostra a mensagem sem gravar envio ou chamar WhatsApp.")
        parser.add_argument("--verificar-instalacao", action="store_true", help="Valida o ambiente sem consultar SCADA ou WhatsApp.")

    def handle(self, *args, **options):
        if options["verificar_instalacao"]:
            if settings.DEBUG or settings.WHATSAPP_DRY_RUN:
                raise CommandError("O agendamento exige DEBUG=False e WHATSAPP_DRY_RUN=False no servidor.")
            self.stdout.write("Ambiente de produção verificado; nenhum envio executado.")
            return
        if not options["dry_run"] and not settings.DEBUG and not settings.WHATSAPP_DRY_RUN:
            reconcile_deliveries()
        result = run_shift_report(dry_run=options["dry_run"])
        if result["status"] == "simulado":
            self.stdout.write("Prévia; nenhuma mensagem enviada.")
            self.stdout.write(result["message"])
            return
        if result["status"] == "processado":
            self.stdout.write(f"Turno processado: {result['total']} pneus; {result['results']}")
        else:
            self.stdout.write(f"{result['status']}: {result['message']}")

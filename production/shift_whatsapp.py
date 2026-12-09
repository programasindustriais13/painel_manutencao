"""Relatório de fim de turno com a mesma apuração histórica do painel."""

import re
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import (
    ProductionMachineConfig,
    ProductionShiftWhatsAppConfig, ProductionShiftWhatsAppDelivery,
)
from .press_overview import build_overview
from .services import ProductionStateService, get_previous_shift


def _number(value):
    return f"{value:,}".replace(",", ".")


def _service_url(path):
    parts = urlsplit(settings.WHATSAPP_SERVICE_URL)
    base = parts.path.rstrip("/").rsplit("/", 1)[0]
    return urlunsplit((parts.scheme, parts.netloc, f"{base}{path}", "", ""))


def _message_id(delivery):
    return f"producao-turno-{delivery.pk}"


def _set_status(delivery, status, detail="", data=None):
    fields = {"status": status, "detail": detail, "updated_at": timezone.now()}
    if isinstance(data, dict) and isinstance(data.get("whatsapp_message_id"), str):
        fields["whatsapp_message_id"] = data["whatsapp_message_id"][:100]
    ProductionShiftWhatsAppDelivery.objects.filter(pk=delivery.pk).update(**fields)
    return status


def _destinations(config):
    destinations = set()
    for recipient in config.recipients.filter(ativo=True):
        number = recipient.telefone_normalizado
        if number.isascii() and number.isdigit() and number.startswith("55") and len(number) in (12, 13):
            destinations.add(number)
    for group in config.groups.filter(is_active=True):
        if group.jid and group.jid.endswith("@g.us"):
            destinations.add(group.jid)
    return sorted(destinations)


def build_shift_report(shift):
    """Usa as 12 prensas e a janela [início, fim) do mesmo cálculo do dashboard."""
    machines = []
    configs = ProductionMachineConfig.objects.select_related("machine").prefetch_related("cavities")
    for config in configs:
        cavities = [{"id": cavity.pk, "nome": cavity.nome, "matriz_nome": ""}
                    for cavity in config.cavities.all()]
        machines.append({"id": config.pk, "nome": config.machine.nome, "cavidades": cavities})
    machines = ProductionStateService.build_press_scope_cards(machines)
    period = {
        "key": "turno_anterior", "label": shift["nome"],
        "start": shift["shift_start_dt"], "end": shift["shift_end_dt"],
    }
    overview = build_overview({"machines": machines}, period)
    if overview.get("period_unavailable") or overview["total_production"] is None:
        raise ValueError(overview.get("history_error") or "Histórico de produção indisponível.")
    return overview


def format_shift_report(shift, overview):
    start = timezone.localtime(shift["shift_start_dt"])
    end = timezone.localtime(shift["shift_end_dt"])
    lines = [
        f"*PRODUÇÃO DE PNEUS | {shift['nome'].upper()}*",
        f"{start:%d/%m %H:%M} a {end:%d/%m %H:%M}",
        f"*Total: {_number(overview['total_production'])} pneus* · "
        f"{overview['presses_with_production']}/{overview['total_presses']} prensas com produção",
        "", "*Por cavidade*",
    ]
    for index, machine in enumerate(overview["machines"], 1):
        items = []
        for cavity in machine["cavidades"]:
            match = re.search(r"(\d+)\s*$", cavity["nome"])
            label = f"C{int(match.group(1)):02d}" if match else cavity["nome"]
            quantity = cavity.get("overview_quantity")
            items.append(f"{label} {_number(quantity) if quantity is not None else '—'}")
        lines.append(f"P{index:02d}: " + " · ".join(items))
    lines.extend(["", "*Por modelo*"])
    lines.extend(f"{item['name']}: {_number(item['quantity'])}"
                 for item in overview["models"])
    if not overview["models"]:
        lines.append("Sem produção no período")
    return "\n".join(lines)


def reconcile_deliveries():
    """Consulta ACKs do WhatsApp; uma resposta incerta nunca vira novo envio."""
    pending = ProductionShiftWhatsAppDelivery.objects.filter(
        status__in=["PREPARANDO", "EM_FILA", "AGUARDANDO"],
        created_at__gte=timezone.now() - timedelta(hours=48),
    ).order_by("created_at")[:100]
    for delivery in pending:
        age = timezone.now() - (delivery.last_attempt_at or delivery.created_at)
        if delivery.status == "PREPARANDO":
            if age > timedelta(minutes=15):
                _set_status(delivery, "INCERTO", "Processo interrompido durante a preparação; conferir antes de repetir.")
            continue
        try:
            response = requests.get(_service_url(f"/messages/{_message_id(delivery)}"), timeout=3)
            if response.status_code == 200:
                data = response.json()
                status = data.get("status") if isinstance(data, dict) else None
                if status in ("server_ack", "delivered", "read"):
                    _set_status(delivery, {
                        "server_ack": "ENVIADO", "delivered": "ENTREGUE", "read": "LIDO",
                    }[status], "Confirmação recebida do WhatsApp.", data)
                elif status == "failed":
                    _set_status(delivery, "FALHA", "WhatsApp informou falha; conferir o destino antes de novo envio.", data)
                elif status == "submitted" and age <= timedelta(minutes=15):
                    _set_status(delivery, "AGUARDANDO", "Aguardando confirmação do WhatsApp.", data)
                elif age > timedelta(minutes=15):
                    _set_status(delivery, "INCERTO", "Sem confirmação após 15 minutos; não repetir automaticamente.")
            elif age > timedelta(minutes=15):
                _set_status(delivery, "INCERTO", "Serviço não confirmou a mensagem; não repetir automaticamente.")
        except (requests.RequestException, ValueError):
            if age > timedelta(minutes=15):
                _set_status(delivery, "INCERTO", "Consulta ao serviço falhou; não repetir automaticamente.")


def run_shift_report(*, dry_run=False, now=None):
    """Chamado a cada minuto; somente o turno encerrado entra na janela de envio."""
    now = timezone.localtime(now or timezone.now())
    config = ProductionShiftWhatsAppConfig.objects.order_by("pk").first()
    if config is None or (not config.enabled and not dry_run):
        return {"status": "desabilitado", "message": "Habilite o relatório no administrador."}
    if not dry_run and (settings.DEBUG or settings.WHATSAPP_DRY_RUN):
        return {"status": "bloqueado", "message": "Envio real bloqueado neste ambiente."}
    shift = get_previous_shift(now)
    elapsed = now - shift["shift_end_dt"]
    if not dry_run and not (timedelta(minutes=config.delay_minutes) <= elapsed < timedelta(hours=2)):
        return {"status": "fora_do_horario", "message": "Aguardando fim do turno e atraso configurado."}
    destinations = _destinations(config)
    if not destinations:
        return {"status": "sem_destinatario", "message": "Selecione números ou grupos ativos no administrador."}
    existing = {item.destination: item for item in ProductionShiftWhatsAppDelivery.objects.filter(
        shift_start=shift["shift_start_dt"], destination__in=destinations,
    )} if not dry_run else {}
    if not dry_run and all(
        destination in existing and not (
            existing[destination].status == "REPETIR" and existing[destination].attempts < 3 and
            existing[destination].updated_at <= now - timedelta(minutes=5)
        ) for destination in destinations
    ):
        return {"status": "ja_processado", "message": "Todos os destinatários deste turno já foram processados."}
    previous = next(iter(existing.values()), None)
    if previous and previous.message and not dry_run:
        message = previous.message
        overview = None
    else:
        try:
            overview = build_shift_report(shift)
        except ValueError as exc:
            return {"status": "sem_historico", "message": str(exc)}
        message = format_shift_report(shift, overview)
    if dry_run:
        return {"status": "simulado", "message": message, "destinations": destinations}

    try:
        health = requests.get(_service_url("/status"), timeout=3)
        data = health.json() if health.status_code == 200 else {}
        if (not isinstance(data, dict) or data.get("tracking_version") != 2 or
                data.get("production_shift_tracking") is not True or
                not data.get("connected") or data.get("circuitTripped")):
            return {"status": "servico_indisponivel", "message": "Serviço WhatsApp sem acompanhamento ou conexão."}
    except (requests.RequestException, ValueError):
        return {"status": "servico_indisponivel", "message": "Serviço WhatsApp indisponível."}

    results = {}
    for destination in destinations:
        with transaction.atomic():
            delivery, created = ProductionShiftWhatsAppDelivery.objects.get_or_create(
                shift_start=shift["shift_start_dt"], destination=destination,
                defaults={"shift_end": shift["shift_end_dt"], "message": message},
            )
            if not created:
                retry = (delivery.status == "REPETIR" and delivery.attempts < 3 and
                         delivery.updated_at <= now - timedelta(minutes=5))
                if not retry or not ProductionShiftWhatsAppDelivery.objects.filter(
                    pk=delivery.pk, status="REPETIR", attempts=delivery.attempts,
                ).update(status="PREPARANDO", updated_at=now):
                    results[destination] = "ja_processado"
                    continue
            delivery.message = message
            delivery.last_attempt_at = now
            delivery.save(update_fields=["message", "last_attempt_at", "updated_at"])
        # A partir daqui uma queda de processo é incerta: nunca repetir automaticamente.
        attempts = delivery.attempts + 1
        ProductionShiftWhatsAppDelivery.objects.filter(pk=delivery.pk).update(attempts=attempts)
        try:
            response = requests.post(settings.WHATSAPP_SERVICE_URL, json={
                "numero": destination, "mensagem": message,
                "origem": "producao_turno", "message_id": _message_id(delivery),
            }, timeout=10)
            if response.status_code in (200, 202):
                results[destination] = _set_status(delivery, "EM_FILA", "Aceita na fila; aguardando confirmação.")
            elif response.status_code in (429, 503):
                retry_status = "REPETIR" if attempts < 3 else "FALHA"
                results[destination] = _set_status(delivery, retry_status, f"Serviço recusou antes da fila (HTTP {response.status_code}).")
            elif response.status_code == 400:
                results[destination] = _set_status(delivery, "FALHA", "Serviço recusou os dados (HTTP 400).")
            else:
                results[destination] = _set_status(delivery, "INCERTO", f"Resposta HTTP {response.status_code}; conferir antes de repetir.")
        except requests.RequestException:
            results[destination] = _set_status(delivery, "INCERTO", "Conexão interrompida durante o envio; conferir antes de repetir.")
    return {"status": "processado", "results": results,
            "total": overview["total_production"] if overview else None}

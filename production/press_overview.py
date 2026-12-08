"""Resumo operacional das prensas baseado nos acumulados já usados pela produção."""

from collections import defaultdict
from bisect import bisect_right
from datetime import datetime, time, timedelta

from django.utils import timezone

from .models import (
    ProductionCavityMatrixInstallation,
    ProductionCavityMatrixInstallationEvent,
    ProductionShiftAccumulated,
)
from .services import get_active_shift, get_previous_shift, resolve_matrix_product_display


PERIOD_LABELS = {
    "turno_atual": "Turno atual",
    "turno_anterior": "Turno anterior",
    "hoje": "Hoje",
    "ontem": "Ontem",
    "7d": "Últimos 7 dias",
    "custom": "Período personalizado",
}


def _parse_local(value):
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return None
    return timezone.make_aware(parsed, timezone.get_current_timezone())


def resolve_period(params):
    """Usa os mesmos atalhos da tela da máquina, com limite para consultas extensas."""
    now = timezone.localtime()
    requested = params.get("periodo", "turno_atual")
    start_raw = params.get("inicio", "")
    end_raw = params.get("fim", "")
    error = ""
    if start_raw or end_raw:
        start, end = _parse_local(start_raw), _parse_local(end_raw)
        if not start or not end:
            error = "Informe início e fim válidos para o período personalizado."
        elif start > end:
            error = "O início do período deve ser anterior ao fim."
        elif end - start > timedelta(days=31):
            error = "Selecione um intervalo de até 31 dias."
        elif start > now:
            error = "O início do período não pode estar no futuro."
        elif end > now:
            end = now
        if not error:
            requested = "custom"
    if error:
        requested = "turno_atual"

    if requested == "custom" and not (start_raw and end_raw):
        requested = "turno_atual"
    if requested == "turno_anterior":
        shift = get_previous_shift(now)
        start, end = shift["shift_start_dt"], shift["shift_end_dt"]
    elif requested == "hoje":
        start = timezone.make_aware(datetime.combine(now.date(), time.min))
        end = now
    elif requested == "ontem":
        day = now.date() - timedelta(days=1)
        start = timezone.make_aware(datetime.combine(day, time.min))
        end = timezone.make_aware(datetime.combine(day, time.max))
    elif requested == "7d":
        start = timezone.make_aware(datetime.combine(now.date() - timedelta(days=6), time.min))
        end = now
    elif requested == "custom":
        pass
    else:
        requested = "turno_atual"
        shift = get_active_shift(now)
        start, end = shift["shift_start_dt"], shift["shift_end_dt"]

    return {
        "key": requested,
        "label": PERIOD_LABELS[requested],
        "start": start,
        "end": end,
        "start_input": timezone.localtime(start).strftime("%Y-%m-%dT%H:%M"),
        "end_input": timezone.localtime(end).strftime("%Y-%m-%dT%H:%M"),
        "error": error,
        "day_granularity": requested in {"hoje", "ontem", "7d", "custom"},
    }


def build_overview(state, period):
    """Soma cavidades uma vez; todos os níveis usam a mesma quantidade."""
    machines = state["machines"]
    cavity_ids = [c["id"] for m in machines for c in m["cavidades"] if c["id"]]
    start, end = period["start"], period["end"]
    rows = ProductionShiftAccumulated.objects.filter(
        cavity_config_id__in=cavity_ids,
        date__range=(start.date(), end.date()),
    ).select_related("shift")

    if period["key"] in {"turno_atual", "turno_anterior"}:
        shift_info = get_active_shift(start + timedelta(seconds=1))
        if shift_info.get("shift_obj"):
            rows = rows.filter(shift=shift_info["shift_obj"])
        else:
            rows = rows.none()

    rows = list(rows)
    current = period["key"] == "turno_atual"
    by_cavity = defaultdict(int)
    historical_models = defaultdict(int)
    labels_by_cavity = defaultdict(set)

    if not current and rows:
        latest_update = max(row.updated_at for row in rows)
        installations = {
            installation.cavity_config_id: installation
            for installation in ProductionCavityMatrixInstallation.objects.filter(
                cavity_config_id__in=cavity_ids
            ).select_related("matrix_catalog")
        }
        events_by_cavity = defaultdict(list)
        for event in ProductionCavityMatrixInstallationEvent.objects.filter(
            cavity_config_id__in=cavity_ids,
            changed_at__lte=latest_update,
        ).select_related("matrix_catalog").order_by("cavity_config_id", "changed_at", "id"):
            events_by_cavity[event.cavity_config_id].append(event)
        event_times = {
            cavity_id: [event.changed_at for event in events]
            for cavity_id, events in events_by_cavity.items()
        }

        def historical_label(row):
            events = events_by_cavity.get(row.cavity_config_id, ())
            if events:
                index = bisect_right(event_times[row.cavity_config_id], row.updated_at) - 1
                if index >= 0:
                    matrix = events[index].matrix_catalog
                    return matrix.nome_exibicao or matrix.nome_scada or matrix.produto or matrix.descricao or matrix.codigo
            installation = installations.get(row.cavity_config_id)
            if installation and installation.updated_at <= row.updated_at:
                matrix = installation.matrix_catalog
                return matrix.nome_exibicao or matrix.nome_scada or matrix.produto or matrix.descricao or matrix.codigo
            raw_matrix = (row.matriz or "").strip()
            if raw_matrix and raw_matrix != "0":
                return resolve_matrix_product_display(raw_matrix)["display"]
            return "Modelo não informado"

    for row in rows:
        by_cavity[row.cavity_config_id] += row.quantity_accumulated
        if not current:
            label = historical_label(row)
            historical_models[label] += row.quantity_accumulated
            if row.quantity_accumulated:
                labels_by_cavity[row.cavity_config_id].add(label)

    model_totals = defaultdict(int)
    configured_cavities = 0
    for machine in machines:
        machine["overview_total"] = 0
        for cavity in machine["cavidades"]:
            cavity_id = cavity["id"]
            if not cavity_id:
                cavity["overview_quantity"] = None
                continue
            configured_cavities += 1
            quantity = by_cavity.get(cavity_id, 0)
            if current and cavity_id not in by_cavity:
                quantity = cavity.get("producao_turno") or 0
            cavity["overview_quantity"] = quantity
            labels = labels_by_cavity.get(cavity_id, set())
            cavity["overview_model_name"] = (
                next(iter(labels)) if len(labels) == 1 else
                "Vários modelos" if labels else cavity.get("matriz_nome") or "Não informado"
            )
            machine["overview_total"] += quantity
            if current:
                matrix = (cavity.get("matriz") or "").strip()
                label = (cavity.get("matriz_nome") or "Modelo não informado") if matrix and matrix != "0" else "Modelo não informado"
                model_totals[label] += quantity

    if not current:
        for label, quantity in historical_models.items():
            model_totals[label] += quantity

    models = sorted(
        ({"name": label, "quantity": quantity}
         for label, quantity in model_totals.items() if quantity),
        key=lambda item: (item["name"] == "Modelo não informado", -item["quantity"], item["name"]),
    )
    total = sum(machine["overview_total"] for machine in machines)
    return {
        "machines": machines,
        "total_production": total,
        "total_presses": len(machines),
        "configured_cavities": configured_cavities,
        "total_cavities": sum(len(m["cavidades"]) for m in machines),
        "models": models,
        "models_count": len(models),
        "period": period,
    }

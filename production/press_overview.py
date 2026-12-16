"""Resumo operacional das prensas e dos incrementos atribuídos a cada modelo."""

from collections import defaultdict
from bisect import bisect_right
from datetime import datetime, time, timedelta

from django.db.models import Sum
from django.utils import timezone

from .models import (
    ProductionCavityMatrixInstallation,
    ProductionCavityMatrixInstallationEvent,
    ProductionModelIncrement,
)
from .scada_production_history import ProductionHistoryUnavailable, production_by_cavity
from .services import get_active_shift, get_previous_shift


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
        end = timezone.make_aware(datetime.combine(now.date(), time.min))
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
        "day_granularity": False,
    }


def _matrix_label(matrix):
    return str(
        matrix.nome_exibicao or matrix.nome_scada or matrix.produto
        or matrix.descricao or matrix.codigo
    )[:150]


def _legacy_transition_attributions(tracked):
    """Resolve incrementos antigos sem mudar seus registros originais."""
    transitions = list(tracked.filter(
        model_key="unknown", source="TRANSITION"
    ).values("cavity_config_id", "observed_at", "quantity"))
    if not transitions:
        return {}

    cavity_ids = {row["cavity_config_id"] for row in transitions}
    latest_reading = max(row["observed_at"] for row in transitions)
    events = defaultdict(list)
    for event in ProductionCavityMatrixInstallationEvent.objects.filter(
        cavity_config_id__in=cavity_ids, changed_at__lte=latest_reading
    ).select_related("matrix_catalog").order_by(
        "cavity_config_id", "changed_at", "id"
    ):
        events[event.cavity_config_id].append(event)
    event_times = {
        cavity_id: [event.changed_at for event in history]
        for cavity_id, history in events.items()
    }
    installations = {
        installation.cavity_config_id: installation
        for installation in ProductionCavityMatrixInstallation.objects.filter(
            cavity_config_id__in=cavity_ids
        ).select_related("matrix_catalog")
    }

    attributed = defaultdict(lambda: defaultdict(int))
    names = {}
    for row in transitions:
        cavity_id = row["cavity_config_id"]
        observed_at = row["observed_at"]
        history = events[cavity_id]
        index = bisect_right(event_times.get(cavity_id, []), observed_at) - 1
        matrix = history[index].matrix_catalog if index >= 0 else None
        if matrix is None:
            installation = installations.get(cavity_id)
            if installation and installation.updated_at <= observed_at:
                matrix = installation.matrix_catalog
        if matrix is None:
            continue
        key = f"catalog:{matrix.pk}"
        attributed[cavity_id][key] += row["quantity"]
        names[key] = _matrix_label(matrix)

    return {
        cavity_id: [
            {"cavity_config_id": cavity_id, "model_key": key,
             "model_name": names[key], "quantity": quantity}
            for key, quantity in totals.items()
        ]
        for cavity_id, totals in attributed.items()
    }


def build_overview(state, period):
    """Soma os avanços do SCADA no mesmo intervalo para todos os filtros."""
    machines = state["machines"]
    cavity_ids = [c["id"] for m in machines for c in m["cavidades"] if c["id"]]
    start, end = period["start"], min(period["end"], timezone.now())
    try:
        by_cavity = production_by_cavity(cavity_ids, start, end)
    except ProductionHistoryUnavailable as exc:
        return {
            "machines": machines,
            "total_production": None,
            "presses_with_production": None,
            "total_presses": len(machines),
            "configured_cavities": len(cavity_ids),
            "total_cavities": sum(len(m["cavidades"]) for m in machines),
            "models": [],
            "models_count": 0,
            "partial_tracking": False,
            "period_unavailable": True,
            "history_error": str(exc),
            "period": period,
        }

    current = period["key"] == "turno_atual"
    tracked = ProductionModelIncrement.objects.filter(
        cavity_config_id__in=cavity_ids, observed_at__gte=start, observed_at__lt=end
    )
    tracked_by_cavity = defaultdict(list)
    for increment in tracked.order_by().values(
        "cavity_config_id", "model_key", "model_name", "source"
    ).annotate(quantity=Sum("quantity")):
        tracked_by_cavity[increment["cavity_config_id"]].append(increment)

    if any(item["model_key"] == "unknown" for items in tracked_by_cavity.values() for item in items):
        for cavity_id, corrections in _legacy_transition_attributions(tracked).items():
            remaining = sum(item["quantity"] for item in corrections)
            transition_total = sum(
                item["quantity"] for item in tracked_by_cavity[cavity_id]
                if item["model_key"] == "unknown" and item["source"] == "TRANSITION"
            )
            if remaining > transition_total:
                continue
            for item in tracked_by_cavity[cavity_id]:
                if item["model_key"] == "unknown" and item["source"] == "TRANSITION":
                    deducted = min(item["quantity"], remaining)
                    item["quantity"] -= deducted
                    remaining -= deducted
            tracked_by_cavity[cavity_id].extend(corrections)

    model_totals = defaultdict(int)
    model_names = {"unknown": "Modelo não informado"}
    quantities = {}
    keys_by_cavity = defaultdict(set)
    partial_tracking = False
    model_discrepancy = False
    for cavity_id in cavity_ids:
        increments = tracked_by_cavity[cavity_id]
        tracked_total = sum(item["quantity"] for item in increments)
        quantity = by_cavity[cavity_id]
        if tracked_total <= quantity:
            for item in increments:
                if not item["quantity"]:
                    continue
                model_totals[item["model_key"]] += item["quantity"]
                model_names[item["model_key"]] = item["model_name"]
                keys_by_cavity[cavity_id].add(item["model_key"])
                if item["model_key"] == "unknown":
                    partial_tracking = True
            residual = quantity - tracked_total
        else:
            # Leituras locais e histórico SCADA divergiram; não atribuir por modelo.
            model_discrepancy = True
            residual = quantity
        if residual:
            partial_tracking = True
            model_totals["unknown"] += residual
            keys_by_cavity[cavity_id].add("unknown")
        quantities[cavity_id] = quantity

    configured_cavities = 0
    for machine in machines:
        machine["overview_total"] = 0
        for cavity in machine["cavidades"]:
            cavity_id = cavity["id"]
            if not cavity_id:
                cavity["overview_quantity"] = None
                continue
            configured_cavities += 1
            quantity = quantities[cavity_id]
            cavity["overview_quantity"] = quantity
            keys = keys_by_cavity.get(cavity_id, set())
            # No turno atual o card mostra a matriz instalada agora. A
            # distribuição da produção permanece baseada nos incrementos.
            if current:
                cavity["overview_model_name"] = cavity.get("matriz_nome") or "Não informado"
            else:
                cavity["overview_model_name"] = (
                    model_names[next(iter(keys))] if len(keys) == 1 else
                    "Vários modelos" if keys else cavity.get("matriz_nome") or "Não informado"
                )
            machine["overview_total"] += quantity

    models = sorted(
        ({"name": model_names[key], "quantity": quantity}
         for key, quantity in model_totals.items() if quantity),
        key=lambda item: (item["name"] == "Modelo não informado", -item["quantity"], item["name"]),
    )
    total = sum(machine["overview_total"] for machine in machines)
    return {
        "machines": machines,
        "total_production": total,
        "presses_with_production": sum(machine["overview_total"] > 0 for machine in machines),
        "total_presses": len(machines),
        "configured_cavities": configured_cavities,
        "total_cavities": sum(len(m["cavidades"]) for m in machines),
        "models": models,
        "models_count": len(models),
        "partial_tracking": partial_tracking,
        "model_discrepancy": model_discrepancy,
        "period": period,
    }

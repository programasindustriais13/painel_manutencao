"""Tendência de pneus produzidos por turno completo, independente do painel."""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from .models import ProductionMachineConfig, ProductionShift
from .scada_production_history import ProductionHistoryUnavailable, production_by_shift_intervals
from .services import ProductionStateService


QUICK_DAYS = (7, 15, 30)
MAX_DAYS = 31


def resolve_trend_period(params, now=None):
    """Datas representam o dia em que cada turno começou."""
    today = timezone.localtime(now or timezone.now()).date()
    start_raw, end_raw = params.get("inicio", ""), params.get("fim", "")
    error = ""
    if start_raw or end_raw:
        try:
            start_date, end_date = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
        except (TypeError, ValueError):
            error = "Informe as duas datas no formato válido."
        else:
            if start_date > end_date:
                error = "A data inicial deve ser anterior ou igual à final."
            elif (end_date - start_date).days >= MAX_DAYS:
                error = "Selecione até 31 dias de início de turno."
            elif end_date > today:
                error = "A data final não pode estar no futuro."
        if not error:
            return {"start_date": start_date, "end_date": end_date, "days": None, "error": ""}
    try:
        days = int(params.get("dias", 7))
    except (TypeError, ValueError):
        days = 7
    if days not in QUICK_DAYS:
        days = 7
    return {
        "start_date": today - timedelta(days=days - 1),
        "end_date": today,
        "days": days,
        "error": error,
    }


def _shift_definitions():
    shifts = list(ProductionShift.objects.filter(ativo=True).order_by("horario_inicial", "ordem_exibicao"))
    if shifts:
        return shifts
    return [
        SimpleNamespace(pk="A", nome="Turno A", horario_inicial=time(6), horario_final=time(18)),
        SimpleNamespace(pk="B", nome="Turno B", horario_inicial=time(18), horario_final=time(6)),
    ]


def build_shift_windows(start_date, end_date, shifts, now):
    """Lista apenas turnos encerrados, identificados pela data de início."""
    windows = []
    day = start_date
    while day <= end_date:
        for shift in shifts:
            start = timezone.make_aware(datetime.combine(day, shift.horario_inicial))
            overnight = shift.horario_final <= shift.horario_inicial
            end_day = day + timedelta(days=1) if overnight else day
            end = timezone.make_aware(datetime.combine(end_day, shift.horario_final))
            if end <= now:
                windows.append({
                    "day": day, "shift_key": str(shift.pk), "shift_name": shift.nome,
                    "start": start, "end": end,
                })
        day += timedelta(days=1)
    windows.sort(key=lambda item: (item["start"], item["end"]))
    return windows


def _configured_cavity_ids():
    machines = []
    configs = ProductionMachineConfig.objects.select_related("machine").prefetch_related("cavities")
    for config in configs:
        machines.append({
            "nome": config.machine.nome,
            "cavidades": [{"id": cavity.pk, "nome": cavity.nome} for cavity in config.cavities.all()],
        })
    cards = ProductionStateService.build_press_scope_cards(machines)
    return [cavity["id"] for machine in cards for cavity in machine["cavidades"] if cavity["id"]]


def build_shift_trend(period, now=None):
    now = timezone.localtime(now or timezone.now())
    shifts = _shift_definitions()
    windows = build_shift_windows(period["start_date"], period["end_date"], shifts, now)
    if windows:
        cavity_ids = _configured_cavity_ids()
        if not cavity_ids:
            raise ProductionHistoryUnavailable("Não há contadores de produção configurados para as prensas BOM.")
        quantities = production_by_shift_intervals(
            cavity_ids, [(item["start"], item["end"]) for item in windows]
        )
        for item, quantity in zip(windows, quantities):
            item["quantity"] = quantity

    dates = [period["start_date"] + timedelta(days=offset)
             for offset in range((period["end_date"] - period["start_date"]).days + 1)]
    by_shift_day = {(item["shift_key"], item["day"]): item for item in windows}
    series = []
    for shift in shifts:
        key = str(shift.pk)
        points = [by_shift_day.get((key, day)) for day in dates]
        series.append({
            "name": shift.nome,
            "hours": f"{shift.horario_inicial:%H:%M}–{shift.horario_final:%H:%M}",
            "values": [point["quantity"] if point else None for point in points],
            "details": [{
                "start": timezone.localtime(point["start"]).strftime("%d/%m/%Y %H:%M"),
                "end": timezone.localtime(point["end"]).strftime("%d/%m/%Y %H:%M"),
                "url": reverse("production:press_overview") + "?" + urlencode({
                    "inicio": timezone.localtime(point["start"]).strftime("%Y-%m-%dT%H:%M"),
                    "fim": timezone.localtime(point["end"]).strftime("%Y-%m-%dT%H:%M"),
                }),
            } if point else None for point in points],
        })

    available = [item for item in windows if item["quantity"] is not None]
    peak = max(available, key=lambda item: item["quantity"]) if available else None
    total = sum(item["quantity"] for item in available)
    return {
        "labels": [day.strftime("%d/%m") for day in dates],
        "series": series,
        "total": total if available else None,
        "average": round(total / len(available), 1) if available else None,
        "peak": peak,
        "available_count": len(available),
        "unavailable_count": len(windows) - len(available),
        "complete_count": len(windows),
        "windows": windows,
    }

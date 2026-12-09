"""Produção por cavidade reconstruída dos contadores históricos do SCADA."""

import hashlib
import logging
import math
from bisect import bisect_right
from datetime import timedelta

from django.core.cache import cache
from django.db import DatabaseError, InterfaceError
from django.db.models import Max, Q
from django.utils import timezone

from .models import ProductionCavityConfig, ScadaDataPoint, ScadaPointValue


logger = logging.getLogger(__name__)
MAX_HISTORY_ROWS = 500_000


class ProductionHistoryUnavailable(Exception):
    """Não há série confiável para informar um total do período."""


def _counter_value(data_type, raw):
    if data_type not in (2, 3) or raw is None:
        raise ProductionHistoryUnavailable("Leitura de contador inválida no histórico do SCADA.")
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise ProductionHistoryUnavailable("Leitura de contador inválida no histórico do SCADA.") from None
    if not math.isfinite(number) or number < 0 or not number.is_integer():
        raise ProductionHistoryUnavailable("Leitura de contador inválida no histórico do SCADA.")
    return int(number)


def add_counter_reading(previous, current):
    """Retorna o incremento; após queda do contador, o novo valor já foi produzido."""
    return current - previous if current >= previous else current


def production_by_cavity(cavity_ids, start, end):
    """Consulta somente SELECT em `scada`, com janela [start, end)."""
    cavity_ids = tuple(sorted(set(cavity_ids)))
    if not cavity_ids:
        return {}
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    if start_ms >= end_ms:
        raise ProductionHistoryUnavailable("Informe um período com início anterior ao fim.")

    configs = dict(ProductionCavityConfig.objects.filter(
        pk__in=cavity_ids
    ).values_list("pk", "xid_producao"))
    configs = {pk: str(xid).strip() if xid else "" for pk, xid in configs.items()}
    if len(configs) != len(cavity_ids) or any(not configs.get(pk) for pk in cavity_ids):
        raise ProductionHistoryUnavailable("Há cavidades sem contador de produção configurado.")
    if len(set(configs.values())) != len(configs):
        raise ProductionHistoryUnavailable("Há cavidades compartilhando o mesmo contador de produção.")

    cache_material = repr((start_ms, end_ms, sorted(configs.items()))).encode()
    cache_key = "scada-production-history:" + hashlib.sha256(cache_material).hexdigest()
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        dp_by_xid = dict(ScadaDataPoint.objects.using("scada").filter(
            xid__in=configs.values()
        ).values_list("xid", "id"))
        if len(dp_by_xid) != len(configs):
            raise ProductionHistoryUnavailable("Há contadores sem histórico cadastrado no SCADA.")
        dp_to_cavity = {dp_by_xid[xid]: cavity_id for cavity_id, xid in configs.items()}
        dp_ids = list(dp_to_cavity)

        previous = {}
        baseline_times = ScadaPointValue.objects.using("scada").filter(
            data_point_id__in=dp_ids, ts__lt=start_ms
        ).values("data_point_id").annotate(last_ts=Max("ts"))
        baseline_filter = Q()
        for item in baseline_times:
            baseline_filter |= Q(data_point_id=item["data_point_id"], ts=item["last_ts"])
        if not baseline_filter:
            raise ProductionHistoryUnavailable("Não há leitura anterior ao início do período no SCADA.")
        baseline_rows = ScadaPointValue.objects.using("scada").filter(
            baseline_filter
        ).order_by("data_point_id", "ts", "id").values_list(
            "data_point_id", "data_type", "point_value"
        )
        for dp_id, data_type, raw in baseline_rows:
            previous[dp_id] = _counter_value(data_type, raw)
        if len(previous) != len(dp_ids):
            raise ProductionHistoryUnavailable("Falta a leitura inicial de uma ou mais cavidades no SCADA.")

        totals = {cavity_id: 0 for cavity_id in cavity_ids}
        rows = ScadaPointValue.objects.using("scada").filter(
            data_point_id__in=dp_ids, ts__gte=start_ms, ts__lt=end_ms
        ).order_by("data_point_id", "ts", "id").values_list(
            "data_point_id", "data_type", "point_value"
        )[:MAX_HISTORY_ROWS + 1]
        for index, (dp_id, data_type, raw) in enumerate(rows.iterator(chunk_size=2000)):
            if index == MAX_HISTORY_ROWS:
                raise ProductionHistoryUnavailable(
                    "O período contém leituras demais para uma consulta segura. Reduza o intervalo."
                )
            current = _counter_value(data_type, raw)
            totals[dp_to_cavity[dp_id]] += add_counter_reading(previous[dp_id], current)
            previous[dp_id] = current
    except (DatabaseError, InterfaceError) as exc:
        logger.warning("Falha ao consultar produção histórica no SCADA: %s", type(exc).__name__)
        raise ProductionHistoryUnavailable("Não foi possível consultar o histórico do SCADA agora.") from exc

    cache.set(cache_key, totals, timeout=60 if end >= timezone.now() - timedelta(minutes=2) else 900)
    return totals


def bucket_counter_rows(intervals_ms, dp_ids, baseline, rows):
    """Distribui incrementos por intervalo [início, fim), inclusive após resets.

    Uma cavidade sem leitura anterior ao início invalida somente os primeiros
    intervalos, até que sua primeira leitura sirva de referência.
    """
    totals = [0] * len(intervals_ms)
    if not intervals_ms:
        return totals
    starts = [start for start, _ in intervals_ms]
    previous = dict(baseline)
    first_known = {dp_id: starts[0] - 1 for dp_id in baseline}
    for dp_id, ts, data_type, raw in rows:
        current = _counter_value(data_type, raw)
        if dp_id in previous:
            interval = bisect_right(starts, ts) - 1
            if interval >= 0 and ts < intervals_ms[interval][1]:
                totals[interval] += add_counter_reading(previous[dp_id], current)
        else:
            first_known[dp_id] = ts
        previous[dp_id] = current
    return [
        quantity if all(first_known.get(dp_id, math.inf) < start for dp_id in dp_ids) else None
        for quantity, (start, _) in zip(totals, intervals_ms)
    ]


def production_by_shift_intervals(cavity_ids, intervals):
    """Consulta o histórico uma vez para vários turnos completos e disjuntos."""
    cavity_ids = tuple(sorted(set(cavity_ids)))
    if not cavity_ids or not intervals:
        return []
    intervals_ms = [(int(start.timestamp() * 1000), int(end.timestamp() * 1000))
                    for start, end in intervals]
    if any(start >= end or (index and start < intervals_ms[index - 1][1])
           for index, (start, end) in enumerate(intervals_ms)):
        raise ProductionHistoryUnavailable("Os turnos configurados se sobrepõem ou têm horários inválidos.")

    configs = dict(ProductionCavityConfig.objects.filter(
        pk__in=cavity_ids
    ).values_list("pk", "xid_producao"))
    configs = {pk: str(xid).strip() if xid else "" for pk, xid in configs.items()}
    if len(configs) != len(cavity_ids) or any(not configs.get(pk) for pk in cavity_ids):
        raise ProductionHistoryUnavailable("Há cavidades sem contador de produção configurado.")
    if len(set(configs.values())) != len(configs):
        raise ProductionHistoryUnavailable("Há cavidades compartilhando o mesmo contador de produção.")

    cache_material = repr((intervals_ms, sorted(configs.items()))).encode()
    cache_key = "scada-production-shifts:" + hashlib.sha256(cache_material).hexdigest()
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    start_ms, end_ms = intervals_ms[0][0], intervals_ms[-1][1]
    try:
        dp_by_xid = dict(ScadaDataPoint.objects.using("scada").filter(
            xid__in=configs.values()
        ).values_list("xid", "id"))
        if len(dp_by_xid) != len(configs):
            raise ProductionHistoryUnavailable("Há contadores sem histórico cadastrado no SCADA.")
        dp_ids = list(dp_by_xid.values())

        baseline_times = ScadaPointValue.objects.using("scada").filter(
            data_point_id__in=dp_ids, ts__lt=start_ms
        ).values("data_point_id").annotate(last_ts=Max("ts"))
        baseline_filter = Q()
        for item in baseline_times:
            baseline_filter |= Q(data_point_id=item["data_point_id"], ts=item["last_ts"])
        baseline = {}
        if baseline_filter:
            baseline_rows = ScadaPointValue.objects.using("scada").filter(
                baseline_filter
            ).order_by("data_point_id", "ts", "id").values_list(
                "data_point_id", "data_type", "point_value"
            )
            for dp_id, data_type, raw in baseline_rows:
                baseline[dp_id] = _counter_value(data_type, raw)

        rows = ScadaPointValue.objects.using("scada").filter(
            data_point_id__in=dp_ids, ts__gte=start_ms, ts__lt=end_ms
        ).order_by("data_point_id", "ts", "id").values_list(
            "data_point_id", "ts", "data_type", "point_value"
        )[:MAX_HISTORY_ROWS + 1]

        def checked_rows():
            for index, row in enumerate(rows.iterator(chunk_size=2000)):
                if index == MAX_HISTORY_ROWS:
                    raise ProductionHistoryUnavailable(
                        "O período contém leituras demais para uma consulta segura. Reduza o intervalo."
                    )
                yield row

        totals = bucket_counter_rows(intervals_ms, dp_ids, baseline, checked_rows())
    except (DatabaseError, InterfaceError) as exc:
        logger.warning("Falha ao consultar tendência de produção no SCADA: %s", type(exc).__name__)
        raise ProductionHistoryUnavailable("Não foi possível consultar o histórico do SCADA agora.") from exc

    recent = intervals[-1][1] >= timezone.now() - timedelta(hours=2)
    cache.set(cache_key, totals, timeout=60 if recent else 900)
    return totals

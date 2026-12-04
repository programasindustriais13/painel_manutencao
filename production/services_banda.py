"""Banda de Rodagem 2: leitura SCADA somente leitura e consolidação local."""
from collections import defaultdict
from datetime import datetime, timedelta, time as dt_time
from math import isfinite
from statistics import mean, pstdev
import logging
import uuid

import requests
from django.conf import settings as django_settings

from django.db import transaction
from django.db.models import Case, When, Value, IntegerField, Q, F
from django.utils import timezone

from .models import (BandaAlertRoute, BandaCheckpoint, BandaModel, BandaOccurrence, BandaOccurrenceDelivery,
                     BandaPointConfig, BandaRoll, BandaSettings, ProductionShift, ScadaDataPoint, ScadaPointValue)
from .services import scada_reader


POINTS = (
    ("ph", "DP_812916", "pH da água dos cochos", "pH"),
    ("temp_extruder", "DP_750932", "Temperatura da banda na saída da extrusora", "°C"),
    ("temp_after", "DP_286394", "Temperatura da banda após os cochos", "°C"),
    ("temp_upper", "DP_473218", "Temperatura do cocho superior", "°C"),
    ("temp_lower", "DP_911795", "Temperatura do cocho inferior", "°C"),
    ("temp_ambient", "DP_006664", "Temperatura ambiente", "°C"),
    # Unidade física depende da configuração do transmissor; não assumir mm.
    ("thickness", "DP_924508", "Espessura na saída da extrusora", ""),
    ("speed", "DP_781301", "Velocidade de saída da extrusora", "m/min"),
    ("meter", "DP_254620", "Contador de metros produzidos", "m"),
    ("model", "DP_681452", "Código do modelo BRE", ""),
    ("stop", "DP_715053", "Extrusora parada por 10 minutos", "BIT"),
    ("nonconformity", "DP_696035", "Possível não esvaziamento", "BIT"),
)
POINT_KEYS = [p[0] for p in POINTS]
ALERT_KEYS = {"stop", "nonconformity"}
TYPE_NAMES = {1: "Binário", 2: "Multistate", 3: "Numérico", 4: "Texto"}


def normalized_code(value):
    try:
        number = float(value)
        return int(number) if isfinite(number) and number >= 0 and number.is_integer() else None
    except (TypeError, ValueError, OverflowError):
        return None


def model_label(value, catalog):
    code = normalized_code(value)
    return catalog.get(code, "Modelo não identificado") if code is not None else "Modelo não identificado"


def scada_datetime(ts):
    return timezone.localtime(datetime.fromtimestamp(ts / 1000, tz=timezone.utc))


def shift_for(at, shifts):
    local_time = timezone.localtime(at).time()
    for shift in shifts:
        start, end = shift.horario_inicial, shift.horario_final
        if (start <= local_time < end) if start < end else (local_time >= start or local_time < end):
            return shift.nome
    return "—"


def point_configs():
    existing = {p.key: p for p in BandaPointConfig.objects.all()}
    return {key: existing.get(key) or BandaPointConfig(key=key, xid=xid, label=label, unit=unit)
            for key, xid, label, unit in POINTS}


def resolve_points(configs):
    active = {key: config for key, config in configs.items() if config.active and config.xid}
    ids = scada_reader.get_data_point_ids([config.xid for config in active.values()])
    return {key: ids.get(config.xid) for key, config in active.items()}


def numeric(value):
    try:
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def valid_value(key, value, data_type, config):
    number = numeric(value)
    if number is None or (key in ALERT_KEYS and (data_type != 1 or number not in (0, 1))):
        return None
    if key == "model" and (data_type not in (2, 3) or normalized_code(number) is None):
        return None
    if key not in ALERT_KEYS | {"model"} and data_type != 3:
        return None
    if config.valid_min is not None and number < config.valid_min:
        return None
    if config.valid_max is not None and number > config.valid_max:
        return None
    return number


def summarize(values):
    return {"mean": mean(values), "min": min(values), "max": max(values), "stddev": pstdev(values)} if values else None


def process_counter(samples, minimum=100, catalog=None, shifts=()):
    """Pure calculation for complete, short and indeterminate reset cycles."""
    catalog = catalog or {}
    rolls = []
    previous = None
    started = None
    observed_zero = False
    model_codes = set()
    for row in sorted(samples, key=lambda item: (item["ts"], item.get("id", 0))):
        value = numeric(row.get("value"))
        if value is None or value < 0:
            observed_zero = False
            continue
        if value == 0:
            if previous is not None and previous > 0:
                classification = ("uncertain" if not observed_zero else
                                  "complete" if previous > minimum else "discarded")
                codes = {code for code in model_codes if code is not None}
                code = next(iter(codes)) if len(codes) == 1 else None
                rolls.append({"source_id": row.get("id"), "ts": row["ts"],
                              "start_ts": started, "final_m": previous,
                              "classification": classification, "model_code": code,
                              "model_name": model_label(code, catalog),
                              "model_changed": len(codes) > 1,
                              "shift": shift_for(scada_datetime(row["ts"]), shifts)})
            observed_zero, started, previous, model_codes = True, None, 0, set()
            continue
        if previous is None or previous == 0:
            started = row["ts"]
        # Uma redução positiva é ambígua, não fecha rolo e invalida o ciclo.
        if previous is not None and 0 < value < previous:
            observed_zero = False
        previous = value
        model_codes.add(normalized_code(row.get("model")))
    return rolls, previous if previous and previous > 0 else None


def collect_incremental(limit_per_point=5000):
    """Chamada pelo coletor único; checkpoint e eventos confirmados na mesma transação local."""
    configs = point_configs()
    ids = resolve_points(configs)
    settings = BandaSettings.objects.first() or BandaSettings()
    shifts = list(ProductionShift.objects.filter(ativo=True))
    catalog = {m.code: m.name for m in BandaModel.objects.filter(active=True)}
    fetched = []
    checkpoints = {cp.key: cp for cp in BandaCheckpoint.objects.all()}
    batch_end = []
    for key, dp_id in ids.items():
        if not dp_id:
            continue
        cp = checkpoints.get(key)
        last_id = cp.last_source_id if cp else 0
        qs = ScadaPointValue.objects.using("scada").filter(data_point_id=dp_id, id__gt=last_id).order_by("id")
        if not cp:
            # Instalação nova: processar janela recente; alertas antigos ficam apenas registrados.
            qs = qs.filter(ts__gte=int((timezone.now() - timedelta(days=31)).timestamp() * 1000))
        rows = list(qs.values("id", "ts", "point_value", "data_type")[:limit_per_point])
        if len(rows) == limit_per_point:
            batch_end.append(rows[-1]["ts"])
        fetched.extend((row["ts"], row["id"], key, row) for row in rows)
    if batch_end:
        # Nunca avançar uma variável para além da janela ainda não carregada de outra.
        watermark = min(batch_end)
        fetched = [item for item in fetched if item[0] <= watermark]
    fetched.sort(key=lambda item: (item[0], item[1]))
    if not fetched:
        return 0
    with transaction.atomic(using="default"):
        locked = {cp.key: cp for cp in BandaCheckpoint.objects.select_for_update().all()}
        # Outra instância pode ter avançado antes do bloqueio local.
        meter_state = dict(locked.get("meter").state) if locked.get("meter") else {}
        for ts, source_id, key, row in fetched:
            cp = locked.get(key)
            if cp and source_id <= cp.last_source_id:
                continue
            if cp is None:
                cp = BandaCheckpoint(key=key)
                locked[key] = cp
            if cp.last_ts is not None and ts < cp.last_ts:
                cp.last_source_id = source_id
                continue  # registro tardio não reordena bordas nem ciclos já consolidados
            previous_event_ts = meter_state.get("last_event_ts")
            if previous_event_ts is not None and meter_state.get("effective_on") and ts >= previous_event_ts:
                meter_state["effective_seconds"] = meter_state.get("effective_seconds", 0) + min(
                    (ts - previous_event_ts) / 1000, configs["meter"].max_age_seconds)
            meter_state["last_event_ts"] = ts
            value = valid_value(key, row["point_value"], row["data_type"], configs[key])
            if value is not None:
                if key == "model":
                    meter_state.setdefault("models", [])
                    code = normalized_code(value)
                    meter_state["current_model"] = code
                    if meter_state.get("started_ts") and code not in meter_state["models"]:
                        meter_state["models"].append(code)
                elif key == "meter":
                    previous = cp.last_value
                    if cp.last_ts is not None and ts - cp.last_ts > configs["meter"].max_age_seconds * 1000:
                        meter_state["seen_zero"] = False
                    if value == 0:
                        if previous is not None and previous > 0:
                            codes = {code for code in meter_state.get("models", []) if code is not None}
                            code = next(iter(codes)) if len(codes) == 1 else None
                            classification = ("uncertain" if not meter_state.get("seen_zero") else
                                              "complete" if previous > settings.minimum_roll_m else "discarded")
                            metrics = {name: {"mean": item["sum"] / item["count"],
                                              "min": item["min"], "max": item["max"], "samples": item["count"]}
                                       for name, item in meter_state.get("metrics", {}).items() if item["count"]}
                            if meter_state.get("started_ts"):
                                metrics["cycle_duration_seconds"] = max(0, (ts - meter_state["started_ts"]) / 1000)
                            metrics["effective_seconds"] = meter_state.get("effective_seconds", 0)
                            BandaRoll.objects.get_or_create(reset_source_id=source_id, defaults={
                                "started_at": scada_datetime(meter_state["started_ts"]) if meter_state.get("started_ts") else None,
                                "completed_at": scada_datetime(ts), "shift_name": shift_for(scada_datetime(ts), shifts),
                                "final_m": previous, "classification": classification,
                                "model_code": code, "model_name": model_label(code, catalog),
                                "model_changed": len(codes) > 1,
                                "metrics": metrics,
                                "data_quality": ("Ciclo parcialmente observado" if classification == "uncertain" else
                                                 "Modelo alterado" if len(codes) > 1 else
                                                 "Telemetria de qualidade insuficiente" if not meter_state.get("metrics") else
                                                 "Reset explícito"),
                            })
                        meter_state.update(seen_zero=True, started_ts=None, models=[], metrics={}, last_advance_ts=None,
                                           effective_seconds=0, effective_on=False)
                    else:
                        if previous is None or previous == 0:
                            meter_state["started_ts"] = ts
                        elif value < previous:
                            meter_state["seen_zero"] = False
                        if previous is not None and value > previous:
                            meter_state["last_advance_ts"] = ts
                        code = meter_state.get("current_model")
                        if code is not None and code not in meter_state.setdefault("models", []):
                            meter_state["models"].append(code)
                    cp.last_value = value
                elif key in ALERT_KEYS:
                    if cp.last_value == 0 and value == 1:
                        BandaOccurrence.objects.get_or_create(kind=key, source_id=source_id, defaults={
                            "occurred_at": scada_datetime(ts), "status": "pending"})
                    cp.last_value = value
                else:
                    cp.last_value = value
                    if key == "speed":
                        meter_state["current_speed"] = value
                    active = (meter_state.get("started_ts") and meter_state.get("last_advance_ts") and
                              ts - meter_state["last_advance_ts"] <= configs["meter"].max_age_seconds * 1000 and
                              (meter_state.get("current_speed") or 0) > settings.minimum_speed_m_min)
                    if key in ("ph", "speed", "thickness", "temp_extruder", "temp_after", "temp_upper", "temp_lower") and active:
                        metrics = meter_state.setdefault("metrics", {})
                        item = metrics.setdefault(key, {"sum": 0, "count": 0, "min": value, "max": value})
                        item["sum"] += value
                        item["count"] += 1
                        item["min"] = min(item["min"], value)
                        item["max"] = max(item["max"], value)
            elif key in ALERT_KEYS:
                cp.last_value = None  # leitura inválida rompe a continuidade da borda
            elif key == "meter":
                meter_state["seen_zero"] = False
                meter_state["last_advance_ts"] = None
            elif key == "speed":
                meter_state["current_speed"] = None
            meter_state["effective_on"] = bool(
                meter_state.get("started_ts") and meter_state.get("last_advance_ts") and
                ts - meter_state["last_advance_ts"] <= configs["meter"].max_age_seconds * 1000 and
                (meter_state.get("current_speed") or 0) > settings.minimum_speed_m_min)
            cp.last_source_id, cp.last_ts = source_id, ts
        meter_cp = locked.get("meter")
        if meter_cp:
            meter_cp.state = meter_state
        for checkpoint in locked.values():
            checkpoint.save(using="default")
    return len(fetched)


def read_history(start, end, configs=None, max_rows=100000):
    configs = configs or point_configs()
    ids = resolve_points(configs)
    inverse = {dp_id: key for key, dp_id in ids.items() if dp_id}
    if not inverse:
        return [], [key for key in POINT_KEYS if key not in ids or not ids[key]]
    start_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    qs = ScadaPointValue.objects.using("scada").filter(
        data_point_id__in=inverse, ts__gte=start_ms, ts__lte=end_ms).order_by("ts", "id")
    raw = list(qs.values("id", "ts", "data_point_id", "data_type", "point_value")[:max_rows + 1])
    if len(raw) > max_rows:
        raise ValueError("O período excede o limite seguro de registros. Reduza o intervalo.")
    timeline = []
    state = {}
    last_ts = {}
    settings = BandaSettings.objects.first() or BandaSettings()
    catalog = {m.code: m.name for m in BandaModel.objects.filter(active=True)}
    shifts = list(ProductionShift.objects.filter(ativo=True))
    last_meter = None
    last_advance_ts = None
    for row in raw:
        key = inverse[row["data_point_id"]]
        value = valid_value(key, row["point_value"], row["data_type"], configs[key])
        if value is not None:
            state[key] = value
            last_ts[key] = row["ts"]
        at = scada_datetime(row["ts"])
        values = {k: state.get(k) if k in last_ts and row["ts"] - last_ts[k] <= configs[k].max_age_seconds * 1000 else None
                  for k in POINT_KEYS}
        remaining = {k: max(0, configs[k].max_age_seconds - (row["ts"] - last_ts[k]) / 1000)
                     if k in last_ts else 0 for k in POINT_KEYS}
        meter = values["meter"]
        speed = values["speed"]
        if key == "meter" and meter is not None:
            if last_meter is not None and meter > last_meter:
                last_advance_ts = row["ts"]
            elif last_meter is not None and meter < last_meter:
                last_advance_ts = None
            last_meter = meter
        effective = (meter is not None and speed is not None and speed > settings.minimum_speed_m_min
                     and last_advance_ts is not None and row["ts"] - last_advance_ts <= configs["meter"].max_age_seconds * 1000)
        model_code = normalized_code(values["model"])
        timeline.append({"ts": row["ts"], "at": at, "shift": shift_for(at, shifts),
                         "values": values, "fresh_key": key, "effective": effective,
                         "remaining": remaining,
                         "quality": f"{sum(value is not None for value in values.values())}/{len(POINT_KEYS)} válidas",
                         "model_code": model_code, "model_name": model_label(model_code, catalog),
                         "delta_rubber": values["temp_extruder"] - values["temp_after"] if values["temp_extruder"] is not None and values["temp_after"] is not None else None,
                         "delta_tanks": values["temp_upper"] - values["temp_lower"] if values["temp_upper"] is not None and values["temp_lower"] is not None else None})
    seen = {inverse[row["data_point_id"]] for row in raw}
    return timeline, [key for key in POINT_KEYS if not ids.get(key) or key not in seen]


def report_stats(timeline, rolls, ph_min=None, ph_max=None, effective_only=True):
    complete = [r for r in rolls if r.classification == "complete"]
    discarded = [r for r in rolls if r.classification == "discarded"]
    effective = [r for r in timeline if r["effective"]] if effective_only else timeline
    fields = ["ph", "speed", "thickness", "temp_extruder", "temp_after", "temp_upper", "temp_lower", "temp_ambient", "delta_rubber", "delta_tanks"]
    stats = {key: summarize([r["values"].get(key) if key in POINT_KEYS else r.get(key)
                             for r in effective if (r["values"].get(key) if key in POINT_KEYS else r.get(key)) is not None
                             and (key not in POINT_KEYS or r.get("fresh_key", key) == key)])
             for key in fields}
    total_m = sum(r.final_m for r in complete)
    by_model = defaultdict(lambda: {"count": 0, "meters": 0, "speed_sum": 0, "speed_samples": 0})
    for roll in complete:
        group = by_model[roll.model_name or "Modelo não identificado"]
        group["count"] += 1
        group["meters"] += roll.final_m
        speed = roll.metrics.get("speed", {})
        group["speed_sum"] += speed.get("mean", 0) * speed.get("samples", 0)
        group["speed_samples"] += speed.get("samples", 0)
    ph_duration = {"below": 0.0, "inside": 0.0, "above": 0.0, "unknown": 0.0, "unclassified": 0.0}
    ordered = sorted(timeline, key=lambda row: row["ts"])
    production_seconds = 0.0
    for current, following in zip(ordered, ordered[1:]):
        if effective_only and not current["effective"]:
            continue
        duration = max(0, min((following["ts"] - current["ts"]) / 1000, 120))
        if current["effective"]:
            duration = min(duration, current.get("remaining", {}).get("meter", 120),
                           current.get("remaining", {}).get("speed", 120))
        if current["effective"]:
            production_seconds += duration
        ph = current["values"]["ph"]
        if ph is not None:
            ph_duration_valid = min(duration, current.get("remaining", {}).get("ph", 120))
            ph_duration["unknown"] += duration - ph_duration_valid
            duration = ph_duration_valid
        bucket = ("unknown" if ph is None else "unclassified" if ph_min is None or ph_max is None else
                  "below" if ph < ph_min else "above" if ph > ph_max else "inside")
        ph_duration[bucket] += duration
    valid_duration = ph_duration["below"] + ph_duration["inside"] + ph_duration["above"]
    measured_duration = valid_duration + ph_duration["unclassified"]
    return {"complete_count": len(complete), "complete_m": total_m,
            "average_m": total_m / len(complete) if complete else None,
            "discarded_count": len(discarded), "discarded_m": sum(r.final_m for r in discarded),
            "production_minutes": production_seconds / 60,
            "models_count": len(by_model), "by_model": dict(by_model), "stats": stats,
            "ph_duration": ph_duration,
            "ph_coverage": measured_duration / (measured_duration + ph_duration["unknown"]) * 100
                           if measured_duration + ph_duration["unknown"] else None,
            "ph_conformity": ph_duration["inside"] / valid_duration * 100 if valid_duration else None}


def alert_message(occurrence):
    when = timezone.localtime(occurrence.occurred_at).strftime("%d/%m/%Y %H:%M:%S")
    if occurrence.kind == "stop":
        return ("⚠️ *ALERTA DE PROCESSO*\n\n*Máquina:* Banda de Rodagem 2\n\n"
                "*Ocorrência:* Extrusora parada há 10 minutos no modo automático.\n\n"
                "*Ação necessária:* Solicitamos que o líder de produção se dirija à máquina e verifique se o procedimento de esvaziamento da extrusora foi realizado corretamente.\n\n"
                "*Objetivo:* Evitar a permanência prolongada de borracha na rosca e o comprometimento da qualidade do material.\n\n"
                f"📅 {when}\n\n_Monitoramento Automático | Pneus Freedom_")
    return ("🚨 *ALERTA DE POSSÍVEL NÃO CONFORMIDADE*\n\n*Máquina:* Banda de Rodagem 2\n\n"
            "*Ocorrência:* Detectada saída de borracha em tempo inferior ao esperado após a retomada da extrusora.\n\n"
            "*Indício:* Possível não realização do procedimento de esvaziamento da extrusora, apesar da confirmação registrada pelo operador.\n\n"
            "*Ação necessária:* O líder de produção deverá investigar a ocorrência e verificar o cumprimento do procedimento operacional.\n\n"
            f"📅 {when}\n\n_Monitoramento Automático | Pneus Freedom_")


def dispatch_occurrences(dry_run=False):
    """Envia cada destino uma vez, com rastreamento próprio e confirmação posterior."""
    now = timezone.now()
    result = []
    base_url = getattr(django_settings, "WHATSAPP_SERVICE_URL", "http://localhost:3000/send").removesuffix("/send")
    routes = {route.kind: route for route in BandaAlertRoute.objects.prefetch_related("recipients", "groups")}
    pending = BandaOccurrence.objects.filter(kind__in=ALERT_KEYS, status__in=["pending", "retry", "queued", "uncertain"])
    pending = pending.annotate(_dispatch_rank=Case(When(status="pending", then=Value(0)),
                                                   When(status="queued", then=Value(1)),
                                                   When(status="uncertain", then=Value(2)),
                                                   default=Value(3), output_field=IntegerField()))
    sent_count = 0
    for occurrence in pending.order_by("_dispatch_rank", "occurred_at")[:30]:
        route = routes.get(occurrence.kind)
        if dry_run:
            if occurrence.delivery_prepared:
                destinations = [(item.destination, item.message_id) for item in occurrence.deliveries.all()]
            else:
                destinations = [(destination, None) for destination in route.destinations()] if route else []
            for destination, message_id in destinations:
                result.append({"numero": destination, "mensagem": alert_message(occurrence),
                               "message_id": message_id or "prévia sem identificador persistido"})
            continue
        if not occurrence.delivery_prepared:
            if now - occurrence.occurred_at > timedelta(minutes=30):
                occurrence.status = "expired"
                occurrence.save(update_fields=["status"])
                continue
            if not route or not route.enabled:
                continue
            destinations = route.destinations()
            if not destinations:
                occurrence.last_error = "Destinatário ativo não configurado"
                occurrence.save(update_fields=["last_error"])
                continue
            with transaction.atomic(using="default"):
                locked = BandaOccurrence.objects.select_for_update().get(pk=occurrence.pk)
                if not locked.delivery_prepared:
                    for destination in destinations:
                        BandaOccurrenceDelivery.objects.get_or_create(occurrence=locked, destination=destination)
                    locked.delivery_prepared = True
                    locked.save(update_fields=["delivery_prepared"])
            occurrence.delivery_prepared = True
            occurrence.last_error = ""
            occurrence.save(update_fields=["last_error"])
        deliveries = list(occurrence.deliveries.all())
        for delivery in deliveries:
            if delivery.status in ("queued", "uncertain"):
                if delivery.last_status_check_at and now - delivery.last_status_check_at < timedelta(seconds=30):
                    continue
                delivery.last_status_check_at = now
                delivery.save(update_fields=["last_status_check_at"])
                try:
                    response = requests.get(f"{base_url}/messages/{delivery.message_id}", timeout=5)
                    if response.status_code == 200:
                        state = response.json().get("status")
                        mapped = {"queued": "queued", "submitted": "queued", "server_ack": "sent",
                                  "delivered": "delivered", "read": "delivered", "failed": "failed"}.get(state)
                        if mapped:
                            delivery.status = mapped
                    elif response.status_code == 404:
                        delivery.status = "uncertain"
                    delivery.save(update_fields=["status"])
                except (requests.RequestException, ValueError):
                    pass
                continue
            if delivery.status not in ("pending", "retry") or not route or not route.enabled or sent_count >= 5:
                continue
            if now - occurrence.occurred_at > timedelta(minutes=30):
                delivery.status = "expired"
                delivery.save(update_fields=["status"])
                continue
            if delivery.last_send_at and now - delivery.last_send_at < timedelta(minutes=2):
                continue
            if delivery.send_attempts >= 3:
                delivery.status = "failed"
                delivery.save(update_fields=["status"])
                continue
            payload = {"origem": "banda_rodagem_2", "numero": delivery.destination,
                       "mensagem": alert_message(occurrence),
                       "message_id": delivery.message_id or f"banda-{uuid.uuid4()}"}
            claimed = BandaOccurrenceDelivery.objects.filter(pk=delivery.pk, status=delivery.status).update(
                message_id=payload["message_id"], last_send_at=now,
                send_attempts=F("send_attempts") + 1, status="uncertain")
            if not claimed:
                continue
            delivery.message_id = payload["message_id"]
            delivery.last_send_at = now
            delivery.send_attempts += 1
            delivery.status = "uncertain"
            result.append(payload)
            sent_count += 1
            try:
                response = requests.post(f"{base_url}/send", json=payload, timeout=8)
                if response.status_code == 202:
                    delivery.status = "queued"
                elif response.status_code == 200:
                    delivery.status = {"server_ack": "sent", "delivered": "delivered", "read": "delivered"}.get(response.json().get("status"), "queued")
                elif response.status_code in (429, 503):
                    delivery.status = "retry"
                    delivery.last_error = f"HTTP {response.status_code}"
                else:
                    delivery.status = "failed"
                    delivery.last_error = f"HTTP {response.status_code}"
                delivery.save(update_fields=["status", "last_error"])
            except requests.RequestException:
                logging.getLogger(__name__).warning("Resultado de envio Banda indeterminado; reconciliar antes de reenviar")
        deliveries = list(occurrence.deliveries.all())
        statuses = [item.status for item in deliveries]
        if all(status == "delivered" for status in statuses):
            occurrence.status = "delivered"
        elif all(status in ("sent", "delivered") for status in statuses):
            occurrence.status = "sent"
        elif any(status == "uncertain" for status in statuses):
            occurrence.status = "uncertain"
        elif any(status in ("queued", "pending", "retry") for status in statuses):
            occurrence.status = "queued" if "queued" in statuses else "retry" if "retry" in statuses else "pending"
        elif any(status in ("sent", "delivered") for status in statuses):
            occurrence.status = "partial"
        else:
            occurrence.status = "failed" if "failed" in statuses else "expired"
        occurrence.send_attempts = sum(item.send_attempts for item in deliveries)
        occurrence.last_send_at = max((item.last_send_at for item in deliveries if item.last_send_at), default=None)
        occurrence.save(update_fields=["status", "send_attempts", "last_send_at"])
    return result

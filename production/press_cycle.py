from collections import defaultdict
from decimal import Decimal, InvalidOperation

from .models import PressCycleStage
from .services import scada_reader


INITIAL_STAGES = {
    "SET_CONF_PRE_VACUO": (10, ""),
    "SET_VACUO_POS_CONF": (20, ""),
    "SET_CONF_POS_VACUO": (30, ""),
    "SETCIRCALTA": (40, ""),
    "SETVULC": (50, ""),
    "SET_DESCOMP_1": (60, "DESCOMPRESSAO_1"),
    "SET_ARCOMPRIMIDO": (60, "DESCOMPRESSAO_1"),
    "SET_DESCOMP_2": (70, ""),
    "SETVACUO": (80, ""),
}

STAGE_ALIASES = {
    "SETARCOMPRIMIDO": "SET_ARCOMPRIMIDO",
    "SET_AR_COMPRIMIDO": "SET_ARCOMPRIMIDO",
    "SETDESCOMP_2": "SET_DESCOMP_2",
}


def read_duration(entry):
    if not entry or entry.get("ts") is None:
        return None
    if entry.get("data_type") == 3:
        value = entry.get("raw_point_value")
    elif entry.get("data_type") == 4:
        value = entry.get("str_value")
    else:
        return None
    if value is None:
        return None
    try:
        seconds = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation:
        return None
    return seconds if seconds.is_finite() and seconds >= 0 else None


def format_duration(seconds):
    minutes, remainder = divmod(seconds, 60)
    label = f"{remainder:f}"
    if "." in label:
        label = label.rstrip("0").rstrip(".")
    label = label.replace(".", ",")
    return f"{minutes:.0f} min {label} s" if minutes else f"{label} s"


def possible_tires(window_seconds, cycle_seconds, interval_seconds, cavities):
    # O primeiro ciclo começa com a prensa pronta. O intervalo só ocorre entre ciclos.
    return int((window_seconds + interval_seconds) // (cycle_seconds + interval_seconds)) * cavities


def project_capacity(stages, interval, cavities, shift_seconds):
    sequential = Decimal(0)
    parallel = {}
    for group, seconds in stages:
        if group:
            parallel[group] = max(seconds, parallel.get(group, Decimal(0)))
        else:
            sequential += seconds
    cycle = sequential + sum(parallel.values())
    return {
        "cycle_seconds": cycle,
        "per_hour": possible_tires(3600, cycle, interval, cavities) if cycle else None,
        "per_shift": possible_tires(shift_seconds, cycle, interval, cavities) if cycle else None,
        "parallel_stages": [index for index, (group, seconds) in enumerate(stages)
                            if group and seconds == parallel[group]],
    }


def build_press_capacity(shift):
    stages = list(PressCycleStage.objects.filter(active=True))
    values = scada_reader.get_last_values_batch([stage.xid for stage in stages]) if stages else {}
    stages_by_press = defaultdict(list)
    for stage in stages:
        stages_by_press[stage.press_number].append(stage)

    shift_seconds = Decimal(str((shift["shift_end_dt"] - shift["shift_start_dt"]).total_seconds()))
    rows = []
    for number, label in PressCycleStage.PRESS_CHOICES:
        cavities = 2 if number <= 8 else 4
        interval = 90 if cavities == 2 else 180
        readings = []
        for stage in stages_by_press[number]:
            duration = read_duration(values.get(stage.xid))
            readings.append({
                "stage": stage,
                "duration": format_duration(duration) if duration is not None else None,
                "seconds": duration,
            })

        projection = None
        if not readings:
            status = "Configuração pendente"
        elif any(item["seconds"] is None for item in readings):
            status = "Leituras pendentes"
        else:
            stages_with_durations = [(item["stage"].parallel_group, item["seconds"]) for item in readings]
            projection = project_capacity(stages_with_durations, interval, cavities, shift_seconds)
            status = "" if projection["cycle_seconds"] else "Tempo total zerado"
        rows.append({
            "number": number,
            "label": label,
            "cavities": cavities,
            "interval": format_duration(Decimal(interval)),
            "interval_seconds": interval,
            "shift_seconds": shift_seconds,
            "readings": readings,
            "status": status,
            "projection": projection,
            "cycle": format_duration(projection["cycle_seconds"]) if not status else None,
            "per_hour": projection["per_hour"] if not status else None,
            "per_shift": projection["per_shift"] if not status else None,
        })
    return rows

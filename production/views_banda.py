import io
import json
import uuid
from urllib.parse import urlencode
from collections import defaultdict
from statistics import mean
from datetime import datetime, timedelta, time

from django import forms
from django.contrib import messages
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .decorators import lider_producao_required, superuser_required
from .models import BandaCheckpoint, BandaInvestigation, BandaModel, BandaOccurrence, BandaPointConfig, BandaRoll, BandaSettings, BandaSettingsAudit, ProductionShift, ScadaDataPoint, ScadaPointValue
from .services_banda import POINTS, TYPE_NAMES, dispatch_occurrences, point_configs, read_history, report_stats, valid_value, scada_datetime


class PointForm(forms.ModelForm):
    class Meta:
        model = BandaPointConfig
        fields = ["xid", "label", "unit", "decimals", "valid_min", "valid_max", "max_age_seconds", "active"]


class SettingsForm(forms.ModelForm):
    class Meta:
        model = BandaSettings
        fields = ["minimum_roll_m", "minimum_speed_m_min", "ph_reference", "ph_min", "ph_max",
                  "ph_limits_approved"]
        labels = {"minimum_roll_m": "Metragem mínima do rolo (m)", "minimum_speed_m_min": "Velocidade mínima de movimento (m/min)",
                  "ph_reference": "Referência de pH", "ph_min": "pH mínimo aprovado", "ph_max": "pH máximo aprovado",
                  "ph_limits_approved": "Faixa de pH aprovada"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            css = "form-check-input" if isinstance(field.widget, forms.CheckboxInput) else (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control")
            field.widget.attrs["class"] = css


class ModelForm(forms.ModelForm):
    class Meta:
        model = BandaModel
        fields = ["code", "name", "is_test", "active", "thickness_nominal", "thickness_min",
                  "thickness_max", "speed_nominal", "speed_min", "speed_max", "temperature_min", "temperature_max"]
        labels = {"code": "Código SCADA", "name": "Modelo BRE", "is_test": "Modelo de teste", "active": "Ativo",
                  "thickness_nominal": "Espessura nominal", "thickness_min": "Espessura mínima", "thickness_max": "Espessura máxima",
                  "speed_nominal": "Velocidade nominal", "speed_min": "Velocidade mínima", "speed_max": "Velocidade máxima",
                  "temperature_min": "Temperatura mínima", "temperature_max": "Temperatura máxima"}


class InvestigationForm(forms.ModelForm):
    class Meta:
        model = BandaInvestigation
        fields = ["result", "note"]


def _period(request):
    now = timezone.localtime()
    today = now.date()
    preset = request.GET.get("periodo", "hoje")
    if preset == "ontem":
        day = today - timedelta(days=1)
        start, end = timezone.make_aware(datetime.combine(day, time.min)), timezone.make_aware(datetime.combine(today, time.min))
    elif preset in ("24h", "7d", "30d"):
        start = now - timedelta(hours=24 if preset == "24h" else 24 * (7 if preset == "7d" else 30))
        end = now
    elif preset == "personalizado":
        try:
            start = timezone.make_aware(datetime.fromisoformat(request.GET["inicio"]))
            end = timezone.make_aware(datetime.fromisoformat(request.GET["fim"]))
        except (KeyError, ValueError):
            raise ValueError("Datas inválidas. Informe início e fim.")
    else:
        start, end = timezone.make_aware(datetime.combine(today, time.min)), now
        preset = "hoje"
    if start >= end or (end - start) > timedelta(days=31) or end > now + timedelta(minutes=1):
        raise ValueError("Selecione um período válido de até 31 dias.")
    return start, end, preset


def _report_data(request):
    start, end, preset = _period(request)
    shift_id = request.GET.get("turno", "")
    model_code = request.GET.get("modelo", "")
    scope = request.GET.get("escopo", "efetiva")
    if shift_id and not shift_id.isdigit():
        raise ValueError("Turno inválido.")
    if model_code and not model_code.isdigit():
        raise ValueError("Modelo inválido.")
    if scope not in ("efetiva", "completo"):
        raise ValueError("Escopo inválido.")
    key = _report_key(start, end, shift_id, model_code, scope)
    data = cache.get(key)
    if data is not None:
        return data
    timeline, missing = read_history(start, end)
    shifts = list(ProductionShift.objects.filter(ativo=True))
    shift = next((s for s in shifts if str(s.pk) == shift_id), None)
    if shift_id and not shift:
        raise ValueError("Turno não encontrado.")
    if model_code and not BandaModel.objects.filter(code=int(model_code)).exists():
        raise ValueError("Modelo não encontrado.")
    if shift:
        timeline = [row for row in timeline if row["shift"] == shift.nome]
    if model_code:
        timeline = [row for row in timeline if row["model_code"] == int(model_code)]
    qs = BandaRoll.objects.filter(completed_at__gte=start, completed_at__lt=end)
    if shift:
        qs = qs.filter(shift_name=shift.nome)
    if model_code:
        qs = qs.filter(model_code=int(model_code), model_changed=False)
    rolls = list(qs.order_by("completed_at"))
    occurrences = list(BandaOccurrence.objects.filter(occurred_at__gte=start, occurred_at__lt=end)
                       .prefetch_related("investigations__author", "deliveries").order_by("-occurred_at"))
    config = BandaSettings.objects.first() or BandaSettings()
    selected = timeline if scope == "completo" else [row for row in timeline if row["effective"]]
    stats = report_stats(timeline, rolls,
                         config.ph_min if config.ph_limits_approved else None,
                         config.ph_max if config.ph_limits_approved else None,
                         effective_only=scope == "efetiva")
    current_roll = None
    if end >= timezone.now() - timedelta(minutes=5):
        checkpoint = BandaCheckpoint.objects.filter(key="meter").first()
        if checkpoint and checkpoint.last_ts and timezone.now() - scada_datetime(checkpoint.last_ts) <= timedelta(seconds=120):
            current_roll = checkpoint.last_value if checkpoint.last_value and checkpoint.last_value > 0 else None
    data = {"start": start, "end": end, "preset": preset, "shift": shift, "model_code": model_code,
            "scope": scope, "timeline": timeline, "selected": selected, "missing": missing,
            "rolls": rolls, "occurrences": occurrences, "config": config, "stats": stats, "current_roll": current_roll}
    cache.set(key, data, 300)
    return data


def _report_key(start, end, shift_id, model_code, scope):
    return "banda-report:" + ":".join([start.isoformat(), end.isoformat(), shift_id, model_code, scope])


@lider_producao_required
def window_stats(request):
    try:
        token = request.GET.get("token", "")
        cached = cache.get("banda-window:" + token) if token else None
        if not cached or cached[0] != request.user.pk:
            return JsonResponse({"error": "Sessão de análise expirada; atualize o relatório."}, status=409)
        data = cached[1]
        start, end = data["start"], data["end"]
        left = datetime.fromisoformat(request.GET["janela_inicio"])
        right = datetime.fromisoformat(request.GET["janela_fim"])
        if left.tzinfo is None or right.tzinfo is None or left >= right or left < start or right > end:
            raise ValueError("Janela inválida.")
    except (KeyError, ValueError):
        return HttpResponseBadRequest("Janela inválida.")
    timeline = [row for row in data["timeline"] if left <= row["at"] <= right]
    rolls = [roll for roll in data["rolls"] if left <= roll.completed_at <= right]
    config = data["config"]
    stats = report_stats(timeline, rolls, config.ph_min if config.ph_limits_approved else None,
                         config.ph_max if config.ph_limits_approved else None,
                         effective_only=data["scope"] == "efetiva")
    return JsonResponse({"complete_count": stats["complete_count"], "complete_m": stats["complete_m"],
                         "average_m": stats["average_m"], "models_count": stats["models_count"],
                         "discarded_count": stats["discarded_count"], "discarded_m": stats["discarded_m"],
                         "production_minutes": stats["production_minutes"],
                         "speed_mean": stats["stats"]["speed"]["mean"] if stats["stats"]["speed"] else None})


@lider_producao_required
def report(request):
    try:
        data = _report_data(request)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    timeline = data["timeline"]
    # Redução apenas visual; os cálculos acima usam todos os registros.
    step = max(1, len(timeline) // 1200)
    kept = {0, len(timeline) - 1} if timeline else set()
    numeric_keys = ("ph", "speed", "thickness", "temp_extruder", "temp_after", "temp_upper",
                    "temp_lower", "temp_ambient", "delta_rubber", "delta_tanks")
    for begin in range(0, len(timeline), step):
        block = timeline[begin:begin + step]
        kept.add(begin)
        for key in numeric_keys:
            valid = [(begin + offset, row["values"].get(key) if key in row["values"] else row.get(key))
                     for offset, row in enumerate(block)]
            valid = [(index, value) for index, value in valid if value is not None]
            if valid:
                kept.add(min(valid, key=lambda item: item[1])[0])
                kept.add(max(valid, key=lambda item: item[1])[0])
    for index, row in enumerate(timeline):
        if (row["fresh_key"] == "meter" and row["values"]["meter"] == 0) or row["fresh_key"] == "model" or \
           (row["fresh_key"] in ("stop", "nonconformity") and row["values"][row["fresh_key"]] == 1):
            kept.add(index)
    plotted = [timeline[index] for index in sorted(kept)]
    chart = [{"ts": row["at"].isoformat(), "effective": row["effective"], "model": row["model_name"],
              **row["values"], "delta_rubber": row["delta_rubber"], "delta_tanks": row["delta_tanks"]}
             for row in plotted]
    groups = defaultdict(lambda: {"meters": 0, "rolls": 0})
    grouping = "%d/%m %Hh" if data["end"] - data["start"] <= timedelta(days=3) else "%d/%m"
    for roll in data["rolls"]:
        if roll.classification != "complete":
            continue
        bucket = roll.completed_at.strftime(grouping)
        groups[bucket]["meters"] += roll.final_m
        groups[bucket]["rolls"] += 1
    thickness_by_model = defaultdict(list)
    model_catalog = {model.code: model for model in BandaModel.objects.all()}
    for row in data["selected"]:
        if row["fresh_key"] == "thickness" and row["values"]["thickness"] is not None:
            thickness_by_model[(row["model_code"], row["model_name"])].append(row["values"]["thickness"])
    thickness_table = []
    for (code, name), values in thickness_by_model.items():
        model = model_catalog.get(code)
        low = model.thickness_min if model else None
        high = model.thickness_max if model else None
        thickness_table.append({"model": name, "mean": mean(values), "min": min(values), "max": max(values),
                                "count": len(values), "within_percent":
                                sum(low <= value <= high for value in values) / len(values) * 100
                                if low is not None and high is not None else None})
    chart_rolls = [{"ts": roll.completed_at.isoformat(), "meters": roll.final_m, "model": roll.model_name,
                    "classification": roll.classification} for roll in data["rolls"]]
    occurrence_summary = {"stop": sum(event.kind == "stop" for event in data["occurrences"]),
                          "nonconformity": sum(event.kind == "nonconformity" for event in data["occurrences"]),
                          "investigated": sum(event.investigations.all().exists() for event in data["occurrences"]),
                          "confirmed": sum(any(item.result == "confirmed" for item in event.investigations.all()) for event in data["occurrences"])}
    analysis_token = uuid.uuid4().hex
    cache.set("banda-window:" + analysis_token, (request.user.pk, data), 300)
    export_query = urlencode({"periodo": "personalizado",
                              "inicio": timezone.localtime(data["start"]).strftime("%Y-%m-%dT%H:%M:%S"),
                              "fim": timezone.localtime(data["end"]).strftime("%Y-%m-%dT%H:%M:%S"),
                              "turno": data["shift"].pk if data["shift"] else "",
                              "modelo": data["model_code"], "escopo": data["scope"]})
    return render(request, "production/banda_report.html", {
        **data, "page": Paginator(timeline, 50).get_page(request.GET.get("page")),
        "chart_data": chart, "chart_rolls": chart_rolls, "production_bars": [{"label": key, **value} for key, value in groups.items()],
        "thickness_table": thickness_table, "analysis_token": analysis_token,
        "occurrence_summary": occurrence_summary,
        "export_query": export_query,
        "ph_chart_limits": {"reference": data["config"].ph_reference,
                            "min": data["config"].ph_min if data["config"].ph_limits_approved else None,
                            "max": data["config"].ph_max if data["config"].ph_limits_approved else None},
        "shifts": ProductionShift.objects.filter(ativo=True),
        "models": BandaModel.objects.filter(active=True), "points": point_configs(),
        "can_investigate": (request.user.is_superuser or request.user.groups.filter(name="Liderança de Produção").exists()),
    })


@superuser_required
def configure(request):
    points = point_configs()
    config = BandaSettings.objects.first() or BandaSettings()
    form = SettingsForm(instance=config)
    point_form = PointForm()
    model_form = ModelForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "settings":
            names = ("minimum_roll_m", "minimum_speed_m_min", "ph_reference", "ph_min", "ph_max", "ph_limits_approved")
            before = {name: getattr(config, name) for name in names}
            form = SettingsForm(request.POST, instance=config)
            if form.is_valid():
                after = {name: form.cleaned_data[name] for name in names}
                with transaction.atomic(using="default"):
                    form.save()
                    if before != after:
                        BandaSettingsAudit.objects.create(author=request.user, before=before, after=after)
                messages.success(request, "Parâmetros da Banda salvos.")
                return redirect("production:banda_config")
            messages.error(request, form.errors.as_text())
        elif action == "point":
            point = points.get(request.POST.get("key"))
            if not point:
                return HttpResponseBadRequest("Variável inválida.")
            point_form = PointForm(request.POST, instance=point)
            if point_form.is_valid():
                point_form.save()
                messages.success(request, "Variável salva.")
                return redirect("production:banda_config")
            messages.error(request, point_form.errors.as_text())
        elif action == "model":
            pk = request.POST.get("pk")
            obj = get_object_or_404(BandaModel, pk=pk) if pk else None
            model_form = ModelForm(request.POST, instance=obj)
            if model_form.is_valid():
                model_form.save()
                messages.success(request, "Modelo salvo.")
                return redirect("production:banda_config")
            messages.error(request, model_form.errors.as_text())
        else:
            return HttpResponseBadRequest("Ação inválida.")
    return render(request, "production/banda_config.html", {
        "points": points.values(), "settings_form": form, "point_form": point_form,
        "model_form": model_form, "models": BandaModel.objects.all(),
    })


@superuser_required
@require_POST
def test_point(request):
    point = get_object_or_404(BandaPointConfig, key=request.POST.get("key"))
    try:
        dp = ScadaDataPoint.objects.using("scada").filter(xid=point.xid).first()
        if not dp:
            result = {"success": False, "xid": point.xid, "status": "XID não localizado"}
        else:
            reading = ScadaPointValue.objects.using("scada").filter(data_point_id=dp.pk).order_by("-ts", "-id").first()
            value = valid_value(point.key, reading.point_value, reading.data_type, point) if reading else None
            result = {"success": True, "xid": point.xid, "scada_name": dp.point_name,
                      "value": value, "data_type": TYPE_NAMES.get(reading.data_type, "Desconhecido") if reading else "Sem leitura",
                      "last_reading": scada_datetime(reading.ts).isoformat() if reading else None,
                      "communication": bool(reading and timezone.now() - scada_datetime(reading.ts) <= timedelta(seconds=point.max_age_seconds)),
                      "configuration_valid": bool(reading and value is not None), "unit": point.unit}
    except Exception:
        result = {"success": False, "xid": point.xid, "status": "SCADA indisponível"}
    return JsonResponse(result)


@superuser_required
def dry_run(request):
    return JsonResponse({"messages": dispatch_occurrences(dry_run=True)})


@lider_producao_required
@require_POST
def investigate(request, pk):
    if not (request.user.is_superuser or request.user.groups.filter(name="Liderança de Produção").exists()):
        return HttpResponse(status=403)
    occurrence = get_object_or_404(BandaOccurrence, pk=pk)
    form = InvestigationForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest(form.errors.as_text())
    with transaction.atomic(using="default"):
        entry = form.save(commit=False)
        entry.occurrence = occurrence
        entry.author = request.user
        entry.save()
    messages.success(request, "Investigação registrada no histórico.")
    return redirect("production:banda_report")


def _sheet(wb, name, headers, rows):
    ws = wb.create_sheet(name)
    ws.append(["PNEUS FREEDOM | Banda de Rodagem 2"])
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    ws.freeze_panes = "A3"
    ws.auto_filter.ref = f"A2:{get_column_letter(len(headers))}{max(2, ws.max_row)}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.print_options.horizontalCentered = True
    ws.print_title_rows = "1:2"
    ws.sheet_view.showGridLines = False
    ws["A1"].font = Font(bold=True, color="8F6418", size=14)
    for cell in ws[2]:
        cell.fill = PatternFill("solid", fgColor="1E293B")
        cell.font = Font(bold=True, color="FFFFFF")
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(38, max(16, max(len(str(c.value or "")) for c in col) + 2))
    for row in ws.iter_rows(min_row=3):
        for cell in row:
            if isinstance(cell.value, datetime):
                cell.number_format = "dd/mm/yyyy hh:mm:ss"
            elif isinstance(cell.value, float):
                cell.number_format = "0.00"
    return ws


@lider_producao_required
def export_excel(request):
    try:
        data = _report_data(request)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    wb = Workbook()
    wb.remove(wb.active)
    stats = data["stats"]
    filters = f"{data['start']:%d/%m/%Y %H:%M} a {data['end']:%d/%m/%Y %H:%M}; turno: {data['shift'] or 'Todos'}; modelo: {data['model_code'] or 'Todos'}; escopo: {data['scope']}"
    _sheet(wb, "Resumo Executivo", ["Indicador", "Valor"], [
        ("Período e filtros", filters), ("Gerado em", timezone.localtime().replace(tzinfo=None)),
        ("Rolos completos", stats["complete_count"]), ("Metragem de rolos completos (m)", stats["complete_m"]),
        ("Comprimento médio (m)", stats["average_m"]), ("Ciclos curtos", stats["discarded_count"]),
        ("Ocorrências", len(data["occurrences"])), ("pH dentro da faixa aprovada (%)", stats["ph_conformity"]),
    ])
    _sheet(wb, "Produção por Modelo", ["Modelo", "Rolos", "Metragem (m)", "Participação (%)"],
           [(name, item["count"], item["meters"], item["meters"] / stats["complete_m"] * 100 if stats["complete_m"] else None)
            for name, item in stats["by_model"].items()])
    roll_headers = ["ID", "Modelo", "Código", "Início", "Conclusão", "Turno", "Metragem (m)", "Duração (s)", "Produção efetiva estimada (s)", "Velocidade média (m/min)", "Espessura média", "pH médio", "Temp. saída média (°C)", "Temp. após cochos média (°C)", "Qualidade"]
    roll_rows = lambda items: [(r.pk, r.model_name, r.model_code, r.started_at.replace(tzinfo=None) if r.started_at else None,
                                r.completed_at.replace(tzinfo=None), r.shift_name, r.final_m,
                                r.metrics.get("cycle_duration_seconds"), r.metrics.get("effective_seconds"), r.metrics.get("speed", {}).get("mean"),
                                r.metrics.get("thickness", {}).get("mean"), r.metrics.get("ph", {}).get("mean"),
                                r.metrics.get("temp_extruder", {}).get("mean"), r.metrics.get("temp_after", {}).get("mean"),
                                r.data_quality) for r in items]
    _sheet(wb, "Rolos Produzidos", roll_headers, roll_rows([r for r in data["rolls"] if r.classification == "complete"]))
    _sheet(wb, "Ciclos Descartados", roll_headers + ["Classificação"],
           [row + (r.classification,) for r, row in zip([r for r in data["rolls"] if r.classification != "complete"],
                                                         roll_rows([r for r in data["rolls"] if r.classification != "complete"]))])
    _sheet(wb, "Qualidade e Processo", ["Variável", "Média", "Mínimo", "Máximo", "Desvio padrão"],
           [(key, item["mean"], item["min"], item["max"], item["stddev"]) for key, item in stats["stats"].items() if item])
    _sheet(wb, "Ocorrências de Processo", ["ID", "Tipo", "Data", "Status", "Destino"],
           [(o.pk, o.kind, o.occurred_at.replace(tzinfo=None), o.status, o.destination_display) for o in data["occurrences"]])
    _sheet(wb, "Investigações", ["Ocorrência", "Data", "Responsável", "Resultado", "Observação"],
           [(o.pk, i.created_at.replace(tzinfo=None), i.author.username, i.get_result_display(), i.note)
            for o in data["occurrences"] for i in o.investigations.all()])
    keys = [p[0] for p in POINTS]
    _sheet(wb, "Dados Históricos", ["Data", "Turno", "Modelo", "Produção estimada", "Variável atualizada"] + keys + ["ΔT borracha", "ΔT cochos", "Qualidade dos dados"],
           [(r["at"].replace(tzinfo=None), r["shift"], r["model_name"], r["effective"], r["fresh_key"])
            + tuple(r["values"].get(key) for key in keys) + (r["delta_rubber"], r["delta_tanks"], r["quality"])
            for r in data["timeline"]])
    for ws in wb.worksheets:
        ws["B1"] = filters
        ws["B1"].font = Font(color="475569", size=9)
    output = io.BytesIO()
    wb.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="banda_rodagem_2.xlsx"'
    return response

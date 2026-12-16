from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core import signing
from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .decorators import lider_producao_required, superuser_required
from .models import PressCycleStage
from .press_cycle import build_press_capacity, format_duration, project_capacity
from .services import get_active_shift


SIMULATION_SALT = "production.press_cycle.simulation"
SHIFT_SIMULATION_SALT = "production.press_cycle.shift_simulation"


class PressCycleStageForm(forms.ModelForm):
    class Meta:
        model = PressCycleStage
        fields = ["name", "xid", "position", "parallel_group", "active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "xid": forms.TextInput(attrs={"class": "form-control"}),
            "position": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "parallel_group": forms.TextInput(attrs={"class": "form-control"}),
            "active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        help_texts = {"parallel_group": "Use o mesmo grupo para etapas simultâneas. Deixe vazio para uma etapa sequencial."}

    def clean_name(self):
        name = self.cleaned_data["name"].strip().upper()
        existing = PressCycleStage.objects.filter(press_number=self.instance.press_number, name__iexact=name)
        if existing.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Esta etapa já está cadastrada na prensa.")
        return name

    def clean_xid(self):
        xid = self.cleaned_data["xid"].strip().upper()
        if not xid.startswith("DP_") or len(xid) == 3 or not xid[3:].replace("_", "").isalnum():
            raise forms.ValidationError("Informe um XID de datapoint, como DP_189471.")
        return xid

    def clean_position(self):
        position = self.cleaned_data["position"]
        if position < 1:
            raise forms.ValidationError("Informe uma ordem maior que zero.")
        return position

    def clean_parallel_group(self):
        return self.cleaned_data["parallel_group"].strip().upper()


@lider_producao_required
def capacity(request):
    shift = get_active_shift()
    rows = build_press_capacity(shift)
    simulators = [row for row in rows if not row["status"]]
    shift_snapshots = {}
    for row in simulators:
        snapshot = {
            "stages": [(item["stage"].parallel_group, str(item["seconds"])) for item in row["readings"]],
            "interval": row["interval_seconds"],
            "cavities": row["cavities"],
            "shift_seconds": str(row["shift_seconds"]),
        }
        row["simulation_token"] = signing.dumps(snapshot, salt=SIMULATION_SALT)
        shift_snapshots[row["number"]] = snapshot
        row["advanced_readings"] = []
        for index, item in enumerate(row["readings"]):
            stage = item["stage"]
            reading = {**item, "index": index}
            if ("vulcanization" not in row
                    and (stage.initial_stage == "SETVULC" or stage.name in ("SETVULC", "SET_VULC"))):
                row["vulcanization"] = reading
            else:
                row["advanced_readings"].append(reading)
    return render(request, "production/press_capacity.html", {
        "rows": rows,
        "shift": shift,
        "simulators": simulators,
        "shift_total": sum(row["per_shift"] for row in simulators) if simulators else None,
        "shift_simulation_token": signing.dumps(shift_snapshots, salt=SHIFT_SIMULATION_SALT) if simulators else "",
    })


def compare_capacity(snapshot, overrides, field_prefix="stage_"):
    current_stages = [(group, Decimal(value)) for group, value in snapshot["stages"]]
    simulated_stages = list(current_stages)
    duration_field = forms.DecimalField(min_value=0, max_digits=18)
    for index, (group, seconds) in enumerate(current_stages):
        field_name = f"{field_prefix}{index}"
        if field_name in overrides:
            try:
                seconds = duration_field.clean(overrides[field_name].strip().replace(",", "."))
            except forms.ValidationError:
                return {
                    "error": "Informe um tempo válido em segundos, igual ou maior que zero.",
                    "field": field_name,
                }
            simulated_stages[index] = (group, seconds)

    shift_seconds = Decimal(snapshot["shift_seconds"])
    current = project_capacity(current_stages, snapshot["interval"], snapshot["cavities"], shift_seconds)
    simulated = project_capacity(simulated_stages, snapshot["interval"], snapshot["cavities"], shift_seconds)
    if not simulated["cycle_seconds"]:
        return {"error": "O tempo total do ciclo deve ser maior que zero."}

    cycle_delta = simulated["cycle_seconds"] - current["cycle_seconds"]
    sign = "+" if cycle_delta > 0 else "−" if cycle_delta < 0 else ""
    return {
        "cycle": format_duration(simulated["cycle_seconds"]),
        "cycle_delta": sign + format_duration(abs(cycle_delta)),
        "per_hour": simulated["per_hour"],
        "per_hour_delta": simulated["per_hour"] - current["per_hour"],
        "per_shift": simulated["per_shift"],
        "per_shift_delta": simulated["per_shift"] - current["per_shift"],
        "parallel_stages": simulated["parallel_stages"],
    }


@lider_producao_required
@require_POST
def simulate_capacity(request):
    try:
        snapshot = signing.loads(request.POST.get("snapshot", ""), salt=SIMULATION_SALT)
    except signing.BadSignature:
        return JsonResponse({"error": "Atualize as leituras para iniciar a simulação."}, status=400)
    result = compare_capacity(snapshot, request.POST)
    return JsonResponse(result, status=400 if "error" in result else 200)


@lider_producao_required
@require_POST
def simulate_shift_capacity(request):
    try:
        snapshots = signing.loads(request.POST.get("snapshot", ""), salt=SHIFT_SIMULATION_SALT)
    except signing.BadSignature:
        return JsonResponse({"error": "Atualize as leituras para iniciar a simulação."}, status=400)

    results = {"shift_total": 0, "shift_delta": 0, "parallel_stages": []}
    for number, snapshot in snapshots.items():
        result = compare_capacity(snapshot, request.POST, field_prefix=f"press_{number}_stage_")
        if "error" in result:
            result["error"] = f"Prensa {int(number):02d}. {result['error']}"
            return JsonResponse(result, status=400)
        results[f"press_{number}_cycle"] = result["cycle"]
        results[f"press_{number}_per_shift"] = result["per_shift"]
        results[f"press_{number}_delta"] = result["per_shift_delta"]
        results["shift_total"] += result["per_shift"]
        results["shift_delta"] += result["per_shift_delta"]
        results["parallel_stages"].extend(f"{number}_{index}" for index in result["parallel_stages"])
    return JsonResponse(results)


@superuser_required
def configure(request, press_number=1, stage_id=None):
    press_labels = dict(PressCycleStage.PRESS_CHOICES)
    if press_number not in press_labels:
        raise Http404("Prensa não encontrada.")

    stages = PressCycleStage.objects.filter(press_number=press_number)
    if stage_id is not None:
        stage = get_object_or_404(stages, pk=stage_id)
    else:
        last_position = stages.order_by("-position").values_list("position", flat=True).first()
        stage = PressCycleStage(press_number=press_number, position=(last_position or 0) + 10)

    form = PressCycleStageForm(request.POST if request.method == "POST" else None, instance=stage)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
        except IntegrityError:
            form.add_error(None, "O XID ou a etapa já foi cadastrado. Confira a lista antes de salvar novamente.")
        else:
            messages.success(request, "Etapa do ciclo salva.")
            return redirect("production:press_cycle_config_press", press_number=press_number)

    return render(request, "production/press_cycle_config.html", {
        "form": form,
        "press_number": press_number,
        "press_label": press_labels[press_number],
        "press_choices": PressCycleStage.PRESS_CHOICES,
        "stages": stages,
        "stage_id": stage_id,
    })

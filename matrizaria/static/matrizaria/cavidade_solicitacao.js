document.addEventListener("DOMContentLoaded", function () {
    for (const form of document.querySelectorAll("form[data-cavity-selector]")) {
        const prensa = form.querySelector('select[name="prensa"]');
        const tipo = form.querySelector('select[name="tipo_servico"]');
        const cavidade = form.querySelector('select[name="cavidade"]');
        if (!prensa || !tipo || !cavidade) continue;
        const group = cavidade.closest("[data-cavidade-group]");
        function refresh() {
            const selectedPrensa = prensa.value;
            const required = tipo.selectedOptions[0]?.dataset.exigeCavidade === "1";
            const selectedCavidade = cavidade.value;
            let selectedIsValid = false;
            for (const option of cavidade.options) {
                if (!option.value) continue;
                const visible = !!selectedPrensa && option.dataset.prensaId === selectedPrensa;
                option.hidden = !visible;
                option.disabled = !visible;
                if (visible && option.value === selectedCavidade) selectedIsValid = true;
            }
            if (!selectedIsValid) cavidade.value = "";
            cavidade.required = required;
            if (group) group.hidden = !selectedPrensa || selectedPrensa === "__MATRIZARIA__";
        }
        prensa.addEventListener("change", refresh);
        tipo.addEventListener("change", refresh);
        refresh();
    }
});

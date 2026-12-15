(() => {
    const simulator = document.getElementById("press-simulator");
    const selector = document.getElementById("simulator-press");
    const forms = Array.from(simulator.querySelectorAll("[data-simulator-form]"));

    function selectPress() {
        for (const form of forms) {
            form.hidden = form.dataset.simulatorForm !== selector.value;
        }
    }

    selector.addEventListener("change", selectPress);
    for (const button of document.querySelectorAll("[data-simulate-press]")) {
        button.hidden = false;
        button.addEventListener("click", () => {
            selector.value = button.dataset.simulatePress;
            selectPress();
            document.getElementById("press-simulator-title").focus();
        });
    }

    for (const form of forms) {
        const inputs = Array.from(form.querySelectorAll("[data-stage-input]"));
        const outputs = Array.from(form.querySelectorAll("[data-simulation-result]"));
        const markers = Array.from(form.querySelectorAll("[data-parallel-index]"));
        const initialValues = outputs.map(output => output.textContent.trim());
        const initialMarkers = markers.filter(marker => !marker.hidden).map(marker => Number(marker.dataset.parallelIndex));
        const status = form.querySelector("[data-simulation-status]");
        let timer;
        let pending;

        function showParallelStages(indices) {
            for (const marker of markers) {
                marker.hidden = !indices.includes(Number(marker.dataset.parallelIndex));
            }
        }

        function restoreResults() {
            outputs.forEach((output, index) => { output.textContent = initialValues[index]; });
            showParallelStages(initialMarkers);
            status.textContent = "";
        }

        function showError(message, fieldName) {
            for (const output of outputs) {
                output.textContent = "—";
            }
            showParallelStages([]);
            status.textContent = message;
            const invalidInput = inputs.find(input => input.name === fieldName);
            if (invalidInput) {
                invalidInput.setAttribute("aria-invalid", "true");
                invalidInput.classList.add("is-invalid");
            }
        }

        async function update() {
            const overrides = inputs.filter(input => input.value.trim() !== input.defaultValue);
            if (!overrides.length) {
                restoreResults();
                return;
            }

            const body = new FormData(form);
            for (const input of inputs) {
                if (!overrides.includes(input)) {
                    body.delete(input.name);
                }
            }
            const controller = new AbortController();
            pending = controller;
            status.textContent = "Calculando…";
            try {
                const response = await fetch(form.action, {method: "POST", body, signal: controller.signal});
                const result = await response.json();
                if (controller.signal.aborted) return;
                if (!response.ok) {
                    showError(result.error, result.field);
                    return;
                }
                for (const output of outputs) {
                    const key = output.dataset.simulationResult;
                    const value = result[key];
                    output.textContent = typeof value === "number" && key.endsWith("_delta") && value > 0
                        ? `+${value}` : value;
                }
                showParallelStages(result.parallel_stages);
                status.textContent = "";
            } catch {
                if (!controller.signal.aborted) {
                    showError("Não foi possível calcular. Edite um tempo para tentar novamente ou atualize as leituras.");
                }
            }
        }

        function clearPending() {
            window.clearTimeout(timer);
            pending?.abort();
            for (const input of inputs) {
                input.removeAttribute("aria-invalid");
                input.classList.remove("is-invalid");
            }
        }

        form.addEventListener("input", () => {
            clearPending();
            timer = window.setTimeout(update, 250);
        });
        form.addEventListener("submit", event => {
            event.preventDefault();
            clearPending();
            update();
        });
        form.addEventListener("reset", () => {
            clearPending();
            restoreResults();
        });
    }

    selectPress();
    simulator.querySelector("[data-simulator-interactive]").hidden = false;
})();

(() => {
    function normalize(value) {
        return value.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
    }

    function numericTerms(value) {
        return (value.match(/\b\d+\b/g) || []).map(number => Number(number));
    }

    document.querySelectorAll("select[data-matrix-search]").forEach(select => {
        const options = Array.from(select.options, option => {
            const searchableText = normalize(`${option.textContent} ${option.dataset.search || ""}`);
            return { option, searchableText, numbers: numericTerms(searchableText) };
        });
        const placeholder = select.dataset.matrixSearch;
        const label = select.labels[0]?.textContent.trim() || "Matriz";
        const search = document.createElement("input");
        search.type = "search";
        search.className = "form-control form-control-sm mb-1";
        search.placeholder = placeholder;
        search.autocomplete = "off";
        search.setAttribute("aria-label", `Buscar opções para ${label}`);
        search.setAttribute("aria-controls", select.id);

        const status = document.createElement("small");
        status.className = "d-block text-body-secondary";
        status.setAttribute("role", "status");
        select.before(search);
        select.after(status);

        function filterOptions() {
            const terms = normalize(search.value).split(/\s+/).filter(Boolean);
            const selectedValue = select.value;
            const visible = [];
            let matches = 0;

            for (const { option, searchableText, numbers } of options) {
                const matchesQuery = option.value && terms.every(term => /^#?\d+$/.test(term)
                    ? numbers.includes(Number(term.replace("#", "")))
                    : searchableText.includes(term));
                if (matchesQuery) {
                    matches += 1;
                }
                if (matchesQuery || !option.value || option.value === selectedValue) {
                    visible.push(option);
                }
            }

            if (terms.length) {
                select.size = Math.max(2, Math.min(visible.length, 5));
            } else {
                select.removeAttribute("size");
            }
            select.replaceChildren(...visible);
            select.value = selectedValue;
            status.textContent = "";
            if (terms.length) {
                if (matches === 0) {
                    status.textContent = "Nenhuma matriz encontrada para esta busca.";
                } else {
                    status.textContent = matches === 1 ? "1 resultado. Selecione na lista." : `${matches} resultados. Selecione na lista.`;
                }
            }
        }

        search.addEventListener("input", filterOptions);
        search.addEventListener("keydown", event => {
            if (event.key === "Enter" && !event.isComposing) {
                event.preventDefault();
                select.focus();
            }
        });
        select.addEventListener("change", filterOptions);
    });
})();

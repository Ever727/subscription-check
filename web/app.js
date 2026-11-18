const form = document.querySelector("#analysis-form");
const result = document.querySelector("#result");
const progress = document.querySelector("#progress");
const errorText = document.querySelector("#form-error");
const analyzeButton = document.querySelector("#analyze");
const examples = document.querySelector("#examples");
const note = document.querySelector("#input-note");
const months = document.querySelector("#months");
const offer = document.querySelector("#offer");
const terms = document.querySelector("#terms");
const neutralNote = "条款仅在本机分析。";
const emptyResult = result.firstElementChild.cloneNode(true);
let revision = 0;

function element(tag, content, className) {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
}

function resetResult(status) {
  revision += 1;
  result.replaceChildren(emptyResult.cloneNode(true));
  errorText.hidden = true;
  progress.textContent = status;
}

form.addEventListener("input", () => {
  resetResult("材料已修改，可以重新核对。");
  note.textContent = neutralNote;
});

async function loadExamples() {
  try {
    const response = await fetch("/examples.json");
    if (!response.ok) return;
    for (const sample of await response.json()) {
      const button = element("button", sample.name, "sample");
      button.type = "button";
      button.addEventListener("click", () => {
        resetResult("已填入模拟材料。");
        months.value = sample.months;
        offer.value = sample.offer;
        terms.value = sample.terms;
        note.textContent = "已填入模拟材料。条款仅在本机分析。";
        analyzeButton.focus();
      });
      examples.append(button);
    }
    examples.hidden = false;
  } catch {
    // Manual entry remains available when samples cannot be loaded.
  }
}

const statusLabels = {
  found: "原文支持",
  missing: "待补充",
  conflict: "有差异",
  not_applicable: "本次无需",
};

function renderFacts(facts) {
  const list = element("div", "", "facts");
  for (const fact of facts) {
    const row = element("div", "", "fact");
    const heading = element("div", "", "fact-heading");
    heading.append(element("h3", fact.label), element("span", statusLabels[fact.status], "status " + fact.status));
    row.append(heading);
    if (fact.values.length > 0) {
      const details = element("details", "", "evidence");
      details.open = fact.status === "conflict";
      details.append(element("summary", fact.values.map((value) => value.text).join(" / ")));
      for (const value of fact.values) {
        for (const source of value.sources) {
          const quote = element("blockquote", "", "quote");
          quote.append(element("span", source.source, "source"), element("p", source.quote));
          details.append(quote);
        }
      }
      row.append(details);
    }
    list.append(row);
  }
  return list;
}

function render(data) {
  const estimate = data.estimate;
  const decision = element("div", "", estimate ? "decision" : "decision needs-review");
  if (estimate) {
    decision.append(
      element("p", `按条款测算 · 计划使用 ${data.months} 个月`, "decision-label"),
      element("p", estimate.amount, "amount")
    );
    if (estimate.months > 1) {
      decision.append(element("p", `${estimate.formula} · 计费 ${estimate.months} 个月`, "formula"));
    }
    for (const line of estimate.notes) decision.append(element("p", line, "condition"));
    if (estimate.extra_period) {
      decision.append(element("p", "如果多扣一期，累计 " + estimate.extra_period + "。", "condition"));
    }
  } else {
    decision.append(element("h3", "费用待核实"));
    const list = element("ul", "", "questions");
    for (const question of data.questions) list.append(element("li", question));
    decision.append(list);
    const button = element("button", "补充或修订条款 →", "jump");
    button.type = "button";
    button.addEventListener("click", () => terms.focus());
    decision.append(button);
  }
  result.replaceChildren(decision, renderFacts(data.facts));
  progress.textContent = estimate ? "核对完成，已显示费用测算。" : "核对完成，请查看待核实条件。";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resetResult("正在核对材料。");
  const current = revision;
  const payload = { months: months.valueAsNumber, offer: offer.value, terms: terms.value };
  analyzeButton.disabled = true;
  result.setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (current !== revision) return;
    if (!response.ok) {
      errorText.textContent = data.error;
      errorText.hidden = false;
      return;
    }
    render(data);
  } catch {
    if (current !== revision) return;
    errorText.textContent = "暂时无法核对材料，请确认本地服务已运行后重试。";
    errorText.hidden = false;
  } finally {
    analyzeButton.disabled = false;
    result.removeAttribute("aria-busy");
  }
});

loadExamples();

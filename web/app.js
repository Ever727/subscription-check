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
const fileInput = document.querySelector("#files");
const dropArea = document.querySelector("#drop-area");
const attachmentList = document.querySelector("#attachments");
const useLocal = document.querySelector("#use-local");
const useModel = document.querySelector("#use-model");
const useSearch = document.querySelector("#use-search");
const modelState = document.querySelector("#model-state");
const service = document.querySelector("#service");
const channel = document.querySelector("#channel");
const providerConsent = document.querySelector("#provider-consent");
const allowProvider = document.querySelector("#allow-provider");
const emptyResult = result.firstElementChild.cloneNode(true);
const attachments = [];
let config;
let isSample = false;
let revision = 0;
let request;

function element(tag, content, className) {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
}

function resetResult(status) {
  revision += 1;
  if (request) {
    request.abort();
    request = null;
    setBusy(false);
  }
  result.replaceChildren(emptyResult.cloneNode(true));
  errorText.hidden = true;
  progress.textContent = status;
}

function showError(message) {
  errorText.textContent = message;
  errorText.hidden = false;
}

function setBusy(busy) {
  analyzeButton.disabled = busy;
  analyzeButton.textContent = busy ? "核对中…" : "核对订阅条件";
  result.setAttribute("aria-busy", String(busy));
}

function updateControls() {
  const remote = useModel.checked || useSearch.checked;
  document.querySelector("#search-settings").hidden = !useSearch.checked;
  service.required = useSearch.checked;
  providerConsent.hidden = !remote;
  const scopes = [];
  if (useModel.checked) scopes.push("模型分析会把本次文字和附件发给 OpenAI。请先遮盖账号、订单号和二维码。");
  if (useSearch.checked) scopes.push("联网搜索只发送服务公开名称和购买渠道。");
  document.querySelector("#provider-note").textContent = scopes.join(" ");
  modelState.hidden = !remote || Boolean(config?.model_configured);
  modelState.textContent = "此实例尚未配置模型。请在启动服务时设置 OpenAI API Key。";
  note.textContent = (isSample ? "已填入模拟材料。" : "") + (remote ? "" : "文字仅在本机分析。");
}

function materialsChanged() {
  resetResult("材料已修改，可以重新核对。");
  allowProvider.checked = false;
  isSample = false;
  updateControls();
}

form.addEventListener("input", (event) => {
  if (event.target !== fileInput && event.target !== allowProvider) materialsChanged();
});

async function loadConfig() {
  try {
    const response = await fetch("/api/config");
    if (!response.ok) return;
    config = await response.json();
    fileInput.accept = Object.keys(config.file_types).join(",");
    channel.replaceChildren(...config.channels.map((value) => element("option", value)));
  } catch {
    // The text form can still be filled before the service becomes available.
  }
  updateControls();
}

function fileLink(attachment, label) {
  const link = element("a", label, "file-link");
  link.href = attachment.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  if (attachment.suffix === ".docx") link.download = attachment.file.name;
  return link;
}

function renderAttachments() {
  attachmentList.hidden = attachments.length === 0;
  attachmentList.replaceChildren(...attachments.map((attachment, index) => {
    const row = element("li", "", "attachment");
    if (attachment.kind === "image") {
      const image = element("img", "", "attachment-thumb");
      image.src = attachment.url;
      image.alt = "";
      row.append(image);
    }
    const label = element("span", attachment.file.name, "attachment-name");
    const remove = element("button", "移除", "quiet");
    remove.type = "button";
    remove.setAttribute("aria-label", "移除 " + attachment.file.name);
    remove.addEventListener("click", () => {
      URL.revokeObjectURL(attachment.url);
      attachments.splice(index, 1);
      materialsChanged();
      renderAttachments();
      document.querySelector("#attach-button").focus();
    });
    row.append(label, fileLink(attachment, "查看"), remove);
    return row;
  }));
}

function addFiles(files) {
  if (!config) {
    showError("暂时无法读取文件设置，请刷新页面后重试。");
    return;
  }
  let error;
  let added = false;
  let total = attachments.reduce((sum, attachment) => sum + attachment.file.size, 0);
  for (const file of files) {
    const suffix = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() || "";
    const format = config.file_types[suffix];
    if (!format) {
      error ??= "请选择页面列出的文件格式。";
    } else if (attachments.length >= config.max_files) {
      error ??= `最多可添加 ${config.max_files} 个附件。`;
    } else if (!file.size || file.size > config.max_file_bytes || total + file.size > config.max_total_bytes) {
      error ??= "请添加有效附件。每个文件最多 8 MB，合计最多 20 MB。";
    } else {
      // Use the chosen format for the preview rather than a user-provided MIME type.
      const preview = new Blob([file], { type: format.mime });
      attachments.push({ file, suffix, kind: format.kind, url: URL.createObjectURL(preview) });
      if (format.kind !== "text") useModel.checked = true;
      total += file.size;
      added = true;
    }
  }
  if (added) {
    materialsChanged();
    renderAttachments();
  }
  if (error) showError(error);
}

document.querySelector("#attach-button").addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  addFiles(fileInput.files);
  fileInput.value = "";
});
dropArea.addEventListener("dragover", (event) => {
  if (event.dataTransfer.types.includes("Files")) {
    event.preventDefault();
    dropArea.classList.add("dragging");
  }
});
dropArea.addEventListener("dragleave", () => dropArea.classList.remove("dragging"));
dropArea.addEventListener("drop", (event) => {
  event.preventDefault();
  dropArea.classList.remove("dragging");
  addFiles(event.dataTransfer.files);
});
form.addEventListener("paste", (event) => {
  const files = event.clipboardData?.files;
  if (files?.length) {
    event.preventDefault();
    addFiles(files);
  }
});

function encodeAttachment(attachment) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: attachment.file.name, data: reader.result.split(",")[1] });
    reader.onerror = () => reject(new Error("无法读取附件，请重新选择。"));
    reader.readAsDataURL(attachment.file);
  });
}

async function loadExamples() {
  try {
    const response = await fetch("/examples.json");
    if (!response.ok) return;
    for (const sample of await response.json()) {
      const button = element("button", sample.name, "sample");
      button.type = "button";
      button.addEventListener("click", () => {
        resetResult("已填入模拟材料。");
        attachments.splice(0).forEach((attachment) => URL.revokeObjectURL(attachment.url));
        renderAttachments();
        months.value = sample.months;
        offer.value = sample.offer;
        terms.value = sample.terms;
        useLocal.checked = true;
        useSearch.checked = false;
        allowProvider.checked = false;
        isSample = true;
        updateControls();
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
  review: "待对照原文",
  confirmed: "已人工核对",
};

function renderQuote(source) {
  const quote = element("blockquote", "", "quote");
  const byline = element("div", "", "source");
  byline.append(element("span", [source.source, source.method, source.location].filter(Boolean).join(" · ")));
  const index = /^F\d+$/.test(source.source_id || "") ? Number(source.source_id.slice(1)) - 1 : -1;
  if (attachments[index]) byline.append(fileLink(attachments[index], "查看附件"));
  quote.append(byline, element("p", source.quote));
  return quote;
}

function renderFacts(facts) {
  const list = element("div", "", "facts");
  for (const fact of facts) {
    const row = element("div", "", "fact");
    const heading = element("div", "", "fact-heading");
    heading.append(element("h3", fact.label), element("span", statusLabels[fact.status], "status " + fact.status));
    row.append(heading);
    if (fact.values.length > 0) {
      const details = element("details", "", "evidence");
      details.open = fact.status === "conflict" || fact.status === "review";
      details.append(element("summary", fact.values.map((value) => value.text).join(" / ")));
      for (const value of fact.values) {
        for (const source of value.sources) {
          details.append(renderQuote(source));
        }
      }
      row.append(details);
    }
    list.append(row);
  }
  return list;
}

async function post(path, payload, signal) {
  let response;
  let data;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    });
    data = await response.json();
  } catch {
    throw new Error("暂时无法连接本地服务，请确认服务已运行后重试。");
  }
  if (!response.ok) throw new Error(data.error || "这次请求未完成，请重试。");
  return data;
}

function renderReview(data) {
  const card = element("div", "", "decision needs-review");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  const label = element("label", "", "review-label");
  label.append(checkbox, "我已对照下方原文，核实模型提取的条款");
  const confirm = element("button", "确认并查看测算", "primary");
  confirm.type = "button";
  confirm.disabled = true;
  const error = element("p", "", "error");
  error.setAttribute("role", "alert");
  checkbox.addEventListener("change", () => { confirm.disabled = !checkbox.checked; });
  confirm.addEventListener("click", async () => {
    const current = revision;
    checkbox.disabled = true;
    confirm.disabled = true;
    error.textContent = "";
    try {
      const accepted = await post("/api/confirm", { token: data.review_token, confirmed: checkbox.checked });
      if (current !== revision) return;
      data.estimate = accepted.estimate;
      data.review_token = undefined;
      for (const fact of data.facts) {
        if (fact.status === "review") fact.status = "confirmed";
      }
      render(data);
      document.querySelector(".decision")?.focus();
    } catch (exception) {
      error.textContent = exception.message;
    } finally {
      checkbox.disabled = false;
      confirm.disabled = !checkbox.checked;
    }
  });
  card.append(element("h3", "对照原文后查看费用"), label, confirm, error);
  return card;
}

function renderDecision(data) {
  if (data.review_token) return renderReview(data);
  const estimate = data.estimate;
  const decision = element("div", "", estimate ? "decision" : "decision needs-review");
  decision.tabIndex = -1;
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
    const button = element("button", "补充或修订条款", "jump");
    button.type = "button";
    button.addEventListener("click", () => terms.focus());
    decision.append(button);
  }
  return decision;
}

function citationLink(citation) {
  const link = element("a", citation.title, "citation");
  link.href = citation.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderCitedText(part) {
  const paragraph = element("p", "", "search-text");
  const chars = Array.from(part.text);
  let offset = 0;
  const trailing = [];
  const citations = [...part.citations].sort((a, b) => (a.start ?? Infinity) - (b.start ?? Infinity));
  for (const citation of citations) {
    const { start, end } = citation;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < offset || end <= start || end > chars.length) {
      trailing.push(citation);
      continue;
    }
    const cited = chars.slice(start, end).join("");
    paragraph.append(chars.slice(offset, start).join(""));
    if (!cited.includes("https://") && !cited.includes("http://")) paragraph.append(cited);
    paragraph.append(" ", citationLink(citation));
    offset = end;
  }
  paragraph.append(chars.slice(offset).join(""));
  for (const citation of trailing) paragraph.append(" ", citationLink(citation));
  return paragraph;
}

function renderSearch(search) {
  const section = element("section", "", "search-result");
  section.append(element("h3", "联网搜索 · 公开资料"));
  if (search.status === "complete") {
    const queried = new Date(search.queried_at);
    section.append(
      element("p", "查询于 " + queried.toLocaleString("zh-CN") + "。请核对适用地区、套餐和渠道。", "muted"),
      ...search.results.map(renderCitedText)
    );
  } else {
    section.append(element("p", search.message || "本次没找到可引用的公开资料。可换用更具体的服务名称或购买渠道重试。"));
  }
  return section;
}

function render(data) {
  const decision = renderDecision(data);
  const blocks = [decision];
  if (data.search) {
    if (data.mode === "search") {
      blocks.unshift(renderSearch(data.search));
    } else {
      blocks.push(renderSearch(data.search));
    }
  }
  for (const caution of data.cautions || []) {
    const details = element("details", "", "evidence caution");
    details.append(element("summary", caution.message), renderQuote(caution.evidence));
    blocks.push(details);
  }
  if (data.facts.length) blocks.push(renderFacts(data.facts));
  result.replaceChildren(...blocks);
  progress.textContent = data.estimate ? "核对完成，已显示费用测算。" :
    data.review_token ? "核对完成，请对照原文确认。" : "核对完成，请查看结果。";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resetResult("正在核对材料。");
  const hasMaterials = offer.value.trim() || terms.value.trim() || attachments.length;
  if (!hasMaterials && !useSearch.checked) {
    showError("请粘贴条款、添加附件，或选择联网搜索。");
    return;
  }
  if (!useModel.checked && attachments.some((attachment) => attachment.kind !== "text")) {
    showError("图片、PDF 和 DOCX 需要使用模型分析。");
    return;
  }
  const remote = (Boolean(hasMaterials) && useModel.checked) || useSearch.checked;
  if (remote && !config?.model_configured) {
    showError("请在启动服务时配置 OpenAI API Key，刷新后再使用模型分析或联网搜索。");
    return;
  }
  if (remote && !allowProvider.checked) {
    showError("请先确认本次发送给模型服务的内容。");
    allowProvider.focus();
    return;
  }

  const current = revision;
  const controller = new AbortController();
  request = controller;
  const payload = {
    months: months.valueAsNumber, offer: offer.value, terms: terms.value,
    mode: useModel.checked ? "model" : "local",
    search: useSearch.checked, service: service.value.trim(), channel: channel.value,
    consent: allowProvider.checked,
  };
  setBusy(true);
  result.replaceChildren(element("div", "正在核对材料…", "empty"));
  try {
    payload.attachments = await Promise.all(attachments.map(encodeAttachment));
    if (current !== revision) return;
    const data = await post("/api/analyze", payload, controller.signal);
    if (current !== revision) return;
    render(data);
    if (matchMedia("(max-width: 730px)").matches) result.scrollIntoView({ block: "start" });
  } catch (error) {
    if (current !== revision) return;
    result.replaceChildren(emptyResult.cloneNode(true));
    showError(error.message);
  } finally {
    if (request === controller) {
      request = null;
      setBusy(false);
    }
  }
});

loadConfig();
loadExamples();

import { setupModels } from "/models.js";

const form = document.querySelector("#composer");
const message = document.querySelector("#message");
const fileInput = document.querySelector("#files");
const attach = document.querySelector("#attach");
const send = document.querySelector("#send");
const draftList = document.querySelector("#draft-files");
const welcome = document.querySelector("#welcome");
const thread = document.querySelector("#thread");
const errorText = document.querySelector("#form-error");

const draft = [];
const filesByTurn = new Map();
let config;
let context = "";
let request;
const modelControls = setupModels(post, () => {
  errorMessage("");
  updateComposer();
});

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function errorMessage(text) {
  errorText.textContent = text;
  errorText.hidden = !text;
}

function updateComposer() {
  send.disabled = Boolean(request) || (!message.value.trim() && !draft.length);
  send.textContent = request ? "分析中…" : "发送";
  attach.disabled = Boolean(request);
  message.readOnly = Boolean(request);
  modelControls.disable(Boolean(request));
}

function externalLink(label, href) {
  const link = element("a", label);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function attachmentLink(item) {
  const link = externalLink("", item.url);
  if (item.suffix === ".docx") link.download = item.file.name;
  if (item.kind === "image") {
    const image = element("img");
    image.src = item.url;
    image.alt = "";
    link.append(image);
  }
  link.append(element("span", item.file.name, "attachment-name"));
  return link;
}

function attachmentTile(item) {
  const tile = element("li", "", "attachment");
  tile.append(attachmentLink(item));
  return tile;
}

function renderDraft() {
  draftList.hidden = !draft.length;
  draftList.replaceChildren(...draft.map((item, index) => {
    const tile = attachmentTile(item);
    const remove = element("button", "移除", "quiet");
    remove.type = "button";
    remove.disabled = Boolean(request);
    remove.setAttribute("aria-label", "移除 " + item.file.name);
    remove.addEventListener("click", () => {
      URL.revokeObjectURL(item.url);
      draft.splice(index, 1);
      renderDraft();
      updateComposer();
      message.focus();
    });
    tile.append(remove);
    return tile;
  }));
}

function addFiles(files) {
  if (request) return;
  if (!config) {
    errorMessage("暂时无法读取附件设置，请刷新页面后重试。");
    return;
  }
  let issue = "";
  let bytes = draft.reduce((total, item) => total + item.file.size, 0);
  for (const file of files) {
    const suffix = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() || "";
    const format = config.file_types[suffix];
    if (!format) {
      issue ||= "支持 PNG、JPG、WebP、PDF、DOCX、TXT 和 Markdown。";
    } else if (draft.length >= config.max_files) {
      issue ||= "每条消息最多可加 " + config.max_files + " 个附件。";
    } else if (!file.size || file.size > config.max_file_bytes || bytes + file.size > config.max_total_bytes) {
      issue ||= "请添加有效文件。单个文件最多 8 MB，合计最多 20 MB。";
    } else {
      const blob = new Blob([file], { type: format.mime });
      draft.push({ file, suffix, kind: format.kind, url: URL.createObjectURL(blob) });
      bytes += file.size;
    }
  }
  errorMessage(issue);
  renderDraft();
  updateComposer();
}

function encodeAttachment(item) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: item.file.name, data: reader.result.split(",")[1] });
    reader.onerror = () => reject(new Error("这个附件无法读取，请重新选择。"));
    reader.readAsDataURL(item.file);
  });
}

async function loadSetup() {
  const [settings, examples] = await Promise.allSettled([
    fetch("/api/config").then((response) => response.json()),
    fetch("/examples.json").then((response) => response.json()),
  ]);
  if (settings.status === "fulfilled" && settings.value.file_types) {
    config = settings.value;
    fileInput.accept = Object.keys(config.file_types).join(",");
    message.maxLength = config.max_message_chars;
    modelControls.update(config);
  } else if (settings.status === "fulfilled" && settings.value.error) {
    errorMessage(settings.value.error);
  }
  if (examples.status === "fulfilled" && Array.isArray(examples.value)) {
    for (const example of examples.value) {
      const button = element("button", example.label, "example");
      button.type = "button";
      button.addEventListener("click", () => {
        message.value = example.message;
        errorMessage("");
        updateComposer();
        message.focus();
      });
      document.querySelector("#examples").append(button);
    }
  }
}

function quoteBlock(source) {
  const block = element("blockquote");
  const byline = element("div", "", "source");
  byline.append(element("span", [source.source, source.method, source.location].filter(Boolean).join(" · ")));
  if (source.url) byline.append(externalLink("打开网页", source.url));
  const index = /^F\d+$/.test(source.source_id || "") ? Number(source.source_id.slice(1)) - 1 : -1;
  const item = filesByTurn.get(source.turn)?.[index];
  if (item) byline.append(externalLink("查看附件", item.url));
  block.append(byline, element("p", source.quote));
  return block;
}

function factsList(facts) {
  const list = element("div", "", "facts");
  for (const fact of facts) {
    if (!fact.values.length) continue;
    const details = element("details", "", "fact");
    details.open = fact.status === "conflict" || fact.status === "review";
    const summary = element("summary");
    summary.append(element("span", fact.label, "fact-label"));
    if (fact.status === "conflict") summary.append(element("span", "有差异", "flag"));
    if (fact.status === "review") summary.append(element("span", "待核对", "flag"));
    summary.append(element("span", fact.values.map((item) => item.text).join(" / "), "fact-value"));
    details.append(summary);
    for (const value of fact.values) for (const source of value.sources) details.append(quoteBlock(source));
    list.append(details);
  }
  return list;
}

function citedText(part) {
  const paragraph = element("p", "", "web-text");
  const chars = Array.from(part.text);
  const citations = [...part.citations].sort((a, b) => (a.start ?? Infinity) - (b.start ?? Infinity));
  let offset = 0;
  const trailing = [];
  function link(citation) {
    const node = externalLink(citation.title, citation.url);
    node.className = "citation";
    return node;
  }
  for (const citation of citations) {
    const { start, end } = citation;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < offset || end <= start || end > chars.length) {
      trailing.push(citation);
      continue;
    }
    const cited = chars.slice(start, end).join("");
    paragraph.append(chars.slice(offset, start).join(""));
    if (!cited.includes("://")) paragraph.append(cited);
    paragraph.append(" ", link(citation));
    offset = end;
  }
  paragraph.append(chars.slice(offset).join(""));
  for (const citation of trailing) paragraph.append(" ", link(citation));
  return paragraph;
}

function webBlock(result) {
  const block = element("section", "", "web");
  if (result.status === "complete") {
    block.append(element("h3", "查到的公开资料"));
    if (result.queried_at) block.append(element("p", "查询于 " + new Date(result.queried_at).toLocaleString("zh-CN"), "hint"));
    block.append(...result.results.map(citedText));
    if (result.note) block.append(element("p", result.note, "hint"));
  } else {
    block.append(element("p", result.message || "这次没找到可引用的公开条款。可以贴原文、页面截图或协议。"));
  }
  return block;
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
    throw new Error("暂时无法连接本地服务，请重试。");
  }
  if (!response.ok) throw new Error(data.error || "这次请求未完成，请重试。");
  return data;
}

function reviewBlock(data, body) {
  const block = element("div", "", "notice");
  const checkbox = element("input");
  checkbox.type = "checkbox";
  const label = element("label");
  label.append(checkbox, "我已对照原文，核实下面标记的条款");
  const confirm = element("button", "确认并查看费用", "primary");
  confirm.type = "button";
  confirm.disabled = true;
  const status = element("p", "", "error");
  status.setAttribute("role", "alert");
  checkbox.addEventListener("change", () => { confirm.disabled = !checkbox.checked; });
  confirm.addEventListener("click", async () => {
    confirm.disabled = true;
    checkbox.disabled = true;
    status.textContent = "";
    try {
      const response = await post("/api/confirm", { token: data.review_token, confirmed: checkbox.checked });
      data.estimate = response.estimate;
      data.review_token = undefined;
      for (const fact of data.facts) {
        if (fact.status === "review") fact.status = "confirmed";
      }
      renderAnswer(body, data);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      checkbox.disabled = false;
      confirm.disabled = !checkbox.checked;
    }
  });
  block.append(element("h3", "对照原文后查看费用"), label, confirm, status);
  return block;
}

function estimateBlock(data) {
  const estimate = data.estimate;
  const block = element("div", "", "estimate");
  let title = "以首个计费月为例";
  if (data.duration_explicit) title = "计划使用 " + data.months + " 个月 · 费用测算";
  else if (estimate.months > 1) title = "按最低订阅期限测算";
  block.append(element("h3", title), element("p", estimate.amount, "amount"));
  if (estimate.months > 1) block.append(element("p", estimate.formula + " · 计费 " + estimate.months + " 个月", "hint"));
  for (const note of estimate.notes) block.append(element("p", note));
  if (estimate.extra_period) block.append(element("p", "如果多扣一期，累计 " + estimate.extra_period + "。"));
  return block;
}

function questionsBlock(data) {
  const block = element("div", "", "guidance");
  if (!data.facts.length) {
    block.append(element("p", data.questions[0]));
    return block;
  }
  block.append(element("p", "还有条件待核实。"));
  const list = element("ul");
  for (const text of data.questions.slice(0, 2)) list.append(element("li", text));
  block.append(list);
  if (data.questions.length > 2) {
    const rest = element("details", "", "remaining");
    rest.append(element("summary", "查看其余待核实条件"));
    const more = element("ul");
    for (const text of data.questions.slice(2)) more.append(element("li", text));
    rest.append(more);
    block.append(rest);
  }
  return block;
}

function renderAnswer(body, data) {
  const nodes = [];
  if (data.service) nodes.push(element("p", data.service, "hint"));
  if (data.estimate) nodes.push(estimateBlock(data));
  else if (data.review_token) nodes.push(reviewBlock(data, body));
  if (data.search) nodes.push(webBlock(data.search));
  const facts = factsList(data.facts);
  if (facts.children.length) nodes.push(facts);
  if (data.questions.length) nodes.push(questionsBlock(data));
  for (const caution of data.cautions || []) {
    const details = element("details", "", "caution");
    details.append(element("summary", caution.message), quoteBlock(caution.evidence));
    nodes.push(details);
  }
  body.replaceChildren(...nodes);
}

function appendTurn(text, files, model) {
  const user = element("article", "", "message user");
  const assistant = element("article", "", "message assistant");
  const body = element("div", "", "assistant-body");
  if (text.trim()) user.append(element("p", text, "user-text"));
  if (files.length) {
    const list = element("ul", "", "sent-files");
    list.append(...files.map(attachmentTile));
    user.append(list);
  }
  assistant.append(element("p", "订阅有数 · " + model.label, "assistant-name"), body);
  const pending = element("p", "正在读取材料，必要时会查找公开条款…");
  pending.dataset.pending = "";
  body.append(pending);
  welcome.hidden = true;
  thread.append(user, assistant);
  assistant.scrollIntoView({ block: "nearest" });
  return { user, assistant, body };
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (request || (!message.value.trim() && !draft.length)) return;
  const model = modelControls.selected();
  if (!model?.ready) {
    errorMessage(config ? "请先在模型配置里添加可用模型。" : "暂时无法连接本地服务，请刷新页面。");
    if (config) modelControls.open();
    return;
  }
  if (draft.some((item) => item.kind === "image" && !model.images || item.suffix === ".pdf" && !model.pdf)) {
    errorMessage("当前模型的图片或 PDF 输入未启用。请切换模型，或调整模型能力。");
    return;
  }
  errorMessage("");
  const controller = new AbortController();
  request = controller;
  const text = message.value;
  const files = [...draft];
  const turn = appendTurn(text, files, model);
  updateComposer();
  renderDraft();
  try {
    const attachments = await Promise.all(files.map(encodeAttachment));
    if (request !== controller) return;
    const data = await post("/api/chat", { message: text, attachments, consent: true, context, model_id: model.id }, controller.signal);
    if (request !== controller) return;
    filesByTurn.set(data.turn, files);
    context = data.context;
    draft.length = 0;
    message.value = "";
    renderAnswer(turn.body, data);
    turn.assistant.scrollIntoView({ block: "start" });
  } catch (error) {
    if (request !== controller) return;
    turn.user.remove();
    turn.assistant.remove();
    welcome.hidden = Boolean(thread.children.length);
    errorMessage(error.message);
  } finally {
    if (request === controller) {
      request = null;
      updateComposer();
      renderDraft();
    }
  }
});

attach.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  addFiles(fileInput.files);
  fileInput.value = "";
});
form.addEventListener("dragover", (event) => {
  if (event.dataTransfer.types.includes("Files")) {
    event.preventDefault();
    form.classList.add("dragging");
  }
});
form.addEventListener("dragleave", () => form.classList.remove("dragging"));
form.addEventListener("drop", (event) => {
  event.preventDefault();
  form.classList.remove("dragging");
  addFiles(event.dataTransfer.files);
});
message.addEventListener("paste", (event) => {
  if (event.clipboardData?.files.length) {
    event.preventDefault();
    addFiles(event.clipboardData.files);
  }
});
message.addEventListener("input", () => {
  errorMessage("");
  updateComposer();
});
message.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!send.disabled) form.requestSubmit();
  }
});
document.querySelector("#new-chat").addEventListener("click", () => {
  request?.abort();
  request = null;
  for (const item of draft.splice(0)) URL.revokeObjectURL(item.url);
  for (const files of filesByTurn.values()) for (const item of files) URL.revokeObjectURL(item.url);
  filesByTurn.clear();
  context = "";
  thread.replaceChildren();
  welcome.hidden = false;
  message.value = "";
  errorMessage("");
  renderDraft();
  updateComposer();
  message.focus();
});

loadSetup();

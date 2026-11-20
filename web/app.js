import { setupModels } from "/models.js";

const form = document.querySelector("#composer");
const message = document.querySelector("#message");
const fileInput = document.querySelector("#files");
const attach = document.querySelector("#attach");
const send = document.querySelector("#send");
const draftList = document.querySelector("#draft-files");
const welcome = document.querySelector("#welcome");
const thread = document.querySelector("#thread");
const threadStatus = document.querySelector("#thread-status");
const errorText = document.querySelector("#form-error");
const historyToggle = document.querySelector("#history-toggle");
const historyPanel = document.querySelector("#history-panel");
const historyList = document.querySelector("#history-list");
const historyStatus = document.querySelector("#history-status");

const draft = [];
const filesByTurn = new Map();
const pendingChats = new Set();
let active = { id: "", turn: 0, load: null };
let historyVersion = 0;
let config;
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

function conversationBusy() {
  return Boolean(active.load) || pendingChats.has(active.id);
}

function updateComposer() {
  const busy = conversationBusy();
  send.disabled = busy || (!message.value.trim() && !draft.length);
  send.textContent = pendingChats.has(active.id) ? "分析中…" : "发送";
  attach.disabled = busy;
  message.readOnly = busy;
  modelControls.disable(busy);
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
  if (item.suffix === ".docx") link.download = item.name;
  if (item.kind === "image") {
    const image = element("img");
    image.src = item.url;
    image.alt = "";
    if (!item.file) image.loading = "lazy";
    link.append(image);
  }
  link.append(element("span", item.name, "attachment-name"));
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
    remove.disabled = conversationBusy();
    remove.setAttribute("aria-label", "移除 " + item.name);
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
  if (conversationBusy()) return;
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
      draft.push({ file, name: file.name, suffix, kind: format.kind, url: URL.createObjectURL(blob) });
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

function clearDraft() {
  for (const item of draft.splice(0)) URL.revokeObjectURL(item.url);
  message.value = "";
  renderDraft();
}

function conversationURL(id) {
  return id ? "/?chat=" + id : "/";
}

function locationConversation() {
  const id = new URLSearchParams(location.search).get("chat");
  return /^[0-9a-f]{32}$/.test(id || "") ? id : "";
}

function expandHistory(expanded) {
  historyPanel.dataset.open = expanded;
  historyToggle.setAttribute("aria-expanded", expanded);
}

function markActiveConversation() {
  for (const link of historyList.children) {
    if (link.dataset.id === active.id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

async function loadHistory() {
  const version = ++historyVersion;
  try {
    const { conversations } = await jsonRequest("/api/conversations");
    if (version !== historyVersion) return;
    historyList.replaceChildren(...conversations.map((chat) => {
      const link = element("a", chat.title, "history-link");
      link.href = conversationURL(chat.id);
      link.dataset.id = chat.id;
      link.title = chat.title;
      link.addEventListener("click", (event) => {
        if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        openConversation(chat.id);
      });
      return link;
    }));
    markActiveConversation();
    historyStatus.hidden = Boolean(conversations.length);
    historyStatus.textContent = "还没有历史会话。";
  } catch (error) {
    if (version !== historyVersion) return;
    historyStatus.textContent = error.message;
    historyStatus.hidden = false;
  }
}

function openConversation(id, navigate = true) {
  expandHistory(false);
  if (navigate && id && id === active.id) return;
  if (navigate && id !== locationConversation()) history.pushState(null, "", conversationURL(id));
  active.load?.abort();
  active = { id, turn: 0, load: null };
  clearDraft();
  filesByTurn.clear();
  thread.replaceChildren();
  threadStatus.hidden = true;
  welcome.hidden = Boolean(id);
  errorMessage("");
  markActiveConversation();
  if (id) {
    restoreConversation(active);
  } else {
    window.scrollTo(0, 0);
    updateComposer();
    if (navigate) message.focus();
  }
}

async function restoreConversation(view) {
  view.load?.abort();
  const controller = new AbortController();
  view.load = controller;
  threadStatus.textContent = "正在打开历史会话…";
  threadStatus.hidden = false;
  updateComposer();
  renderDraft();
  try {
    const { turns } = await jsonRequest("/api/conversations/" + view.id, { signal: controller.signal });
    if (active !== view || view.load !== controller) return;
    filesByTurn.clear();
    thread.replaceChildren();
    welcome.hidden = true;
    let last;
    for (const saved of turns) last = appendSavedTurn(saved, view.id);
    view.turn = turns[turns.length - 1].number;
    last.assistant.scrollIntoView({ block: "start" });
  } catch (error) {
    if (active !== view || view.load !== controller) return;
    welcome.hidden = Boolean(thread.children.length);
    if (error.status !== 404 || !pendingChats.has(view.id)) errorMessage(error.message);
  } finally {
    if (active === view && view.load === controller) {
      view.load = null;
      threadStatus.hidden = true;
      updateComposer();
      renderDraft();
    }
  }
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

async function jsonRequest(path, options) {
  let response;
  let data;
  try {
    response = await fetch(path, options);
    data = await response.json();
  } catch {
    throw new Error("暂时无法连接本地服务，请重试。");
  }
  if (!response.ok) {
    const error = new Error(data.error || "这次请求未完成，请重试。");
    error.status = response.status;
    throw error;
  }
  return data;
}

function post(path, payload) {
  return jsonRequest(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

function reviewBlock(body, id, number) {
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
      const answer = await post("/api/confirm", { conversation_id: id, turn: number, confirmed: checkbox.checked });
      if (body.isConnected) renderAnswer(body, answer, id, number);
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

function renderAnswer(body, data, id, number) {
  const nodes = [];
  if (data.service) nodes.push(element("p", data.service, "hint"));
  if (data.estimate) nodes.push(estimateBlock(data));
  else if (data.needs_review) nodes.push(reviewBlock(body, id, number));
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

function appendTurn(text, files, modelLabel) {
  const user = element("article", "", "message user");
  const assistant = element("article", "", "message assistant");
  const body = element("div", "", "assistant-body");
  if (text.trim()) user.append(element("p", text, "user-text"));
  if (files.length) {
    const list = element("ul", "", "sent-files");
    list.append(...files.map(attachmentTile));
    user.append(list);
  }
  assistant.append(element("p", "订阅有数 · " + modelLabel, "assistant-name"), body);
  welcome.hidden = true;
  thread.append(user, assistant);
  return { user, assistant, body };
}

function appendSavedTurn(saved, id) {
  filesByTurn.set(saved.number, saved.attachments);
  const turn = appendTurn(saved.message, saved.attachments, saved.model_label);
  renderAnswer(turn.body, saved.answer, id, saved.number);
  return turn;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (conversationBusy() || (!message.value.trim() && !draft.length)) return;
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
  const view = active;
  if (!view.id) {
    view.id = crypto.randomUUID().replaceAll("-", "");
    history.replaceState(null, "", conversationURL(view.id));
  }
  const id = view.id;
  pendingChats.add(id);
  const text = message.value;
  const files = [...draft];
  const turn = appendTurn(text, files, model.label);
  const pending = element("p", "正在读取材料，必要时会查找公开条款…");
  pending.dataset.pending = "";
  turn.body.append(pending);
  turn.assistant.scrollIntoView({ block: "nearest" });
  updateComposer();
  renderDraft();
  try {
    const attachments = await Promise.all(files.map(encodeAttachment));
    const saved = await post("/api/chat", {
      conversation_id: id, after_turn: view.turn, message: text, attachments, consent: true, model_id: model.id,
    });
    if (active === view) {
      clearDraft();
      turn.user.remove();
      turn.assistant.remove();
      view.turn = saved.number;
      appendSavedTurn(saved, id).assistant.scrollIntoView({ block: "start" });
    } else if (active.id === id) {
      await restoreConversation(active);
    }
    loadHistory();
  } catch (error) {
    if (active === view) {
      turn.user.remove();
      turn.assistant.remove();
      welcome.hidden = Boolean(thread.children.length);
    }
    if (active.id === id) {
      const current = active;
      if (error.status === 409) await restoreConversation(current);
      if (active === current) errorMessage(error.message);
    }
  } finally {
    pendingChats.delete(id);
    if (active.id === id) {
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
document.querySelector("#new-chat").addEventListener("click", () => openConversation(""));
historyToggle.addEventListener("click", () => expandHistory(historyToggle.getAttribute("aria-expanded") === "false"));
window.addEventListener("popstate", () => openConversation(locationConversation(), false));
window.addEventListener("focus", loadHistory);

openConversation(locationConversation(), false);
loadHistory();
loadSetup();

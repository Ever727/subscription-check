import { setupModels } from "/models.js";
import { editImage, previewDialog } from "/privacy.js";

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
const historyBackdrop = document.querySelector("#history-backdrop");
const chatWorkspace = document.querySelector("#chat-workspace");
const chatScroll = document.querySelector("#chat-scroll");
const chatTitle = document.querySelector("#chat-title");
const mobileLayout = window.matchMedia("(max-width: 740px)");

const draft = [];
const filesByTurn = new Map();
const pendingChats = new Set();
const runningJobs = new Map();
const pendingTurns = new Map();
const monitoringJobs = new Map();
try {
  for (const [id, token, nextTurn] of JSON.parse(sessionStorage.getItem("subscription-active-jobs") || "[]").slice(0, 2)) {
    if (/^[a-f0-9]{32}$/.test(id) && /^[A-Za-z0-9_-]{30,64}$/.test(token)) {
      runningJobs.set(id, { job_id: token, message: "正在恢复分析进度…", status: "running",
        expectedNumber: Number.isInteger(nextTurn) && nextTurn > 0 ? nextTurn : null });
      pendingChats.add(id);
    }
  }
} catch { /* Stored job tokens are optional; history remains on the server. */ }
let active = { id: "", turn: 0, revision: 0, saved: false, load: null };
let preparingFiles = false;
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
  return preparingFiles || Boolean(active.load) || pendingChats.has(active.id);
}

function updateComposer() {
  message.style.height = "auto";
  message.style.height = Math.min(message.scrollHeight, 180) + "px";
  const busy = conversationBusy();
  send.disabled = busy || (!message.value.trim() && !draft.length);
  send.textContent = pendingChats.has(active.id) ? "处理中…" : "预览并发送";
  attach.disabled = busy;
  message.readOnly = busy;
  modelControls.disable(busy);
  for (const field of document.querySelectorAll("#task-inputs input, #task-inputs select")) field.disabled = busy;
  document.querySelector("#delete-chat").hidden = !active.saved;
  document.querySelector("#delete-chat").disabled = busy;
  for (const button of document.querySelectorAll("[data-review-turn]")) button.disabled = busy || Number(button.dataset.reviewTurn) !== active.turn;
}

function storeJobs() {
  try { sessionStorage.setItem("subscription-active-jobs", JSON.stringify([...runningJobs].map(([id, job]) => [id, job.job_id, job.expectedNumber]))); }
  catch { /* Saving opaque progress tokens is optional. */ }
}

async function pollAnalysis(id) {
  const job = runningJobs.get(id);
  let failures = 0;
  while (true) {
    let result;
    try {
      result = await jsonRequest("/api/jobs/" + encodeURIComponent(job.job_id));
      failures = 0;
    } catch (error) {
      if (error.status === 404) {
        runningJobs.delete(id); pendingChats.delete(id); storeJobs();
        throw error;
      }
      if (++failures >= 3) throw new Error("进度连接暂时中断。任务可能仍在运行，刷新页面可恢复进度，或稍后从历史查看结果。");
      await new Promise(resolve => setTimeout(resolve, 1000));
      continue;
    }
    Object.assign(job, { status: result.status, message: result.message, events: result.events || [] });
    const record = pendingTurns.get(id);
    if (record) Object.assign(record, { status: result.status, message: result.message, events: result.events || [] });
    paintPendingTurn(id);
    if (active.id === id) updateComposer();
    if (["complete", "error", "cancelled"].includes(result.status)) {
      runningJobs.delete(id); pendingChats.delete(id); storeJobs();
      if (result.status === "complete") return result.result;
      const error = new Error(result.message);
      error.status = result.error_status;
      error.jobStatus = result.status;
      throw error;
    }
    await new Promise(resolve => setTimeout(resolve, 750));
  }
}

function processSteps(events) {
  const list = element("ol", "", "process-steps");
  for (const event of events || []) {
    const step = element("li");
    if (Number.isFinite(event.seconds)) step.append(element("time", Math.round(event.seconds) + " 秒"));
    step.append(document.createTextNode(event.message));
    list.append(step);
  }
  return list;
}

function analysisProcess(events = [], search) {
  const details = element("details", "", "analysis-process");
  details.append(element("summary", "分析过程" + (events.length ? ` · ${events.length} 个步骤` : "")));
  if (events.length) details.append(processSteps(events));
  if (search) details.append(webBlock(search));
  return details;
}

function discardPendingTurn(id) {
  const record = pendingTurns.get(id);
  if (!record) return;
  record.turn?.user.remove(); record.turn?.assistant.remove();
  for (const file of record.files || []) URL.revokeObjectURL(file.url);
  pendingTurns.delete(id);
}

async function stopAnalysis(id) {
  const job = runningJobs.get(id);
  if (!job) return;
  try {
    const result = await post("/api/jobs/cancel", { job_id: job.job_id });
    Object.assign(job, { status: result.status, message: result.message });
    const record = pendingTurns.get(id);
    if (record) Object.assign(record, { status: result.status, message: result.message });
    paintPendingTurn(id);
  } catch (error) {
    const record = pendingTurns.get(id);
    if (record) { record.error = error.message; paintPendingTurn(id); }
  }
}

function retryAnalysis(id) {
  const record = pendingTurns.get(id);
  if (!record || active.id !== id || conversationBusy()) return;
  if (message.value.trim() || draft.length) {
    record.error = "输入框里还有新草稿，请先处理草稿再重试这一轮。";
    paintPendingTurn(id);
    return;
  }
  message.value = record.text;
  draft.push(...record.files.map(file => ({ ...file, url: URL.createObjectURL(file.file) })));
  document.querySelector("#update-kind").value = record.updateKind;
  for (const key of ["service", "channel", "plan"]) document.querySelector("#scope-" + key).value = record.scope[key] || "";
  discardPendingTurn(id);
  renderDraft(); updateComposer();
  form.requestSubmit();
}

function paintPendingTurn(id) {
  const record = pendingTurns.get(id);
  if (!record || active.id !== id) return;
  welcome.hidden = true;
  if (!record.turn) record.turn = appendTurn(record.text || "", record.files || [], record.modelLabel || "正在恢复的任务");
  else if (!record.turn.assistant.isConnected) thread.append(record.turn.user, record.turn.assistant);
  if (!record.ui) {
    const details = element("details", "", "analysis-process");
    const summary = element("summary");
    summary.setAttribute("role", "status");
    const steps = element("div");
    details.append(summary, steps);
    const failure = element("p", "", "error");
    const actions = element("div", "", "process-actions");
    const stop = element("button", "停止", "quiet");
    const retry = element("button", "重新预览并重试", "secondary");
    const resume = element("button", "重新连接进度", "secondary");
    for (const button of [stop, retry, resume]) button.type = "button";
    stop.addEventListener("click", () => stopAnalysis(id));
    retry.addEventListener("click", () => retryAnalysis(id));
    resume.addEventListener("click", () => monitorAnalysis(id));
    actions.append(stop, retry, resume);
    record.turn.body.replaceChildren(details, failure, actions);
    record.ui = { summary, steps, failure, stop, retry, resume };
  }
  const { summary, steps, failure, stop, retry, resume } = record.ui;
  summary.textContent = "分析过程 · " + ({ error: "分析未完成", cancelled: "已停止", disconnected: "连接中断" }[record.status] || record.message || "正在准备分析…");
  const signature = JSON.stringify(record.events || []);
  if (record.eventSignature !== signature) {
    steps.replaceChildren(processSteps(record.events));
    record.eventSignature = signature;
  }
  failure.textContent = record.error || (["error", "cancelled", "disconnected"].includes(record.status) ? record.message : "");
  failure.hidden = !failure.textContent;
  stop.hidden = !runningJobs.has(id);
  stop.disabled = record.status === "cancelling";
  retry.hidden = runningJobs.has(id) || !(record.text || record.files?.length);
  resume.hidden = record.status !== "disconnected";
}

function monitorAnalysis(id) {
  if (monitoringJobs.has(id)) return monitoringJobs.get(id);
  const record = pendingTurns.get(id);
  if (record) record.error = "";
  const promise = (async () => {
    try {
      await pollAnalysis(id);
      discardPendingTurn(id);
      if (active.id === id) await restoreConversation(active);
      loadHistory();
    } catch (error) {
      const record = pendingTurns.get(id);
      if (record) {
        record.status = runningJobs.has(id) ? "disconnected" : error.jobStatus || "error";
        record.message = error.message;
        paintPendingTurn(id);
      }
      // A restarted service may have committed the answer before its job token
      // disappeared. Read history before offering another paid request.
      if ([404, 409].includes(error.status) && active.id === id) await restoreConversation(active);
    } finally {
      monitoringJobs.delete(id);
      if (active.id === id) { updateComposer(); renderDraft(); paintPendingTurn(id); }
    }
  })();
  monitoringJobs.set(id, promise);
  return promise;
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
    if (item.kind === "image") {
      const edit = element("button", "继续遮盖", "quiet");
      edit.type = "button";
      edit.disabled = conversationBusy();
      edit.addEventListener("click", async () => {
        const view = active;
        view.fileEdit = new AbortController();
        preparingFiles = true;
        updateComposer();
        try {
          const file = await editImage(item.file, view.fileEdit.signal);
          if (file && active === view) {
            if (file.size > config.max_file_bytes) throw new Error("处理后的图片超过 8 MB，请先缩小图片。");
            const total = draft.reduce((bytes, attachment) => bytes + (attachment === item ? file.size : attachment.file.size), 0);
            if (total > config.max_total_bytes) throw new Error("处理后的附件合计超过 20 MB，请先缩小图片。");
            URL.revokeObjectURL(item.url);
            Object.assign(item, { file, name: file.name, suffix: ".png", url: URL.createObjectURL(file) });
          }
        } catch (error) { if (active === view) errorMessage(error.message); }
        finally { preparingFiles = false; renderDraft(); updateComposer(); }
      });
      tile.append(edit);
    }
    return tile;
  }));
}

async function addFiles(files) {
  if (conversationBusy()) return;
  if (!config) {
    errorMessage("暂时无法读取附件设置，请刷新页面后重试。");
    return;
  }
  files = Array.from(files);
  const view = active;
  view.fileEdit = new AbortController();
  preparingFiles = true;
  updateComposer();
  let issue = "";
  let bytes = draft.reduce((total, item) => total + item.file.size, 0);
  for (let file of files) {
    if (active !== view) break;
    let suffix = file.name.match(/\.[^.]+$/)?.[0].toLowerCase() || "";
    const format = config.file_types[suffix];
    if (!format) {
      issue ||= "支持 PNG、JPG、WebP、PDF、DOCX、TXT 和 Markdown。";
    } else if (draft.length >= config.max_files) {
      issue ||= "每条消息最多可加 " + config.max_files + " 个附件。";
    } else if (!file.size || file.size > config.max_file_bytes || bytes + file.size > config.max_total_bytes) {
      issue ||= "请添加有效文件。单个文件最多 8 MB，合计最多 20 MB。";
    } else {
      try {
        if (format.kind === "image") {
          file = await editImage(file, view.fileEdit.signal);
          if (active !== view) break;
          if (!file) continue;
          suffix = ".png";
        }
        file = new File([file], "attachment-" + (draft.length + 1) + suffix, { type: config.file_types[suffix].mime });
        if (file.size > config.max_file_bytes || bytes + file.size > config.max_total_bytes) throw new Error("处理后的图片过大，请先缩小图片再添加。");
      } catch (error) { issue ||= error.message; continue; }
      const blob = new Blob([file], { type: config.file_types[suffix].mime });
      draft.push({ file, name: file.name, suffix, kind: format.kind, url: URL.createObjectURL(blob) });
      bytes += file.size;
    }
  }
  preparingFiles = false;
  if (active === view) errorMessage(issue);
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

function expandHistory(expanded, restoreFocus = false) {
  expanded = mobileLayout.matches && expanded;
  historyPanel.dataset.open = String(expanded);
  historyToggle.setAttribute("aria-expanded", String(expanded));
  historyToggle.setAttribute("aria-label", expanded ? "关闭会话列表" : "打开会话列表");
  historyBackdrop.hidden = !expanded;
  historyPanel.inert = mobileLayout.matches && !expanded;
  if (mobileLayout.matches && !expanded) historyPanel.setAttribute("aria-hidden", "true");
  else historyPanel.removeAttribute("aria-hidden");
  chatWorkspace.inert = expanded;
  if (expanded) document.querySelector("#new-chat").focus();
  else if (restoreFocus) historyToggle.focus();
}

function markActiveConversation() {
  const selected = Array.from(historyList.children).find(link => link.dataset.id === active.id);
  chatTitle.textContent = selected?.textContent || (active.saved ? "订阅核对" : "新对话");
  chatTitle.title = chatTitle.textContent;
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
  active.preview?.abort();
  active.fileEdit?.abort();
  active = { id, turn: 0, revision: 0, saved: false, load: null };
  for (const field of document.querySelectorAll("#task-inputs input")) field.value = "";
  document.querySelector("#update-kind").value = "supplement";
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
    chatScroll.scrollTo(0, 0);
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
    const snapshot = await jsonRequest("/api/conversations/" + view.id, { signal: controller.signal });
    const { turns } = snapshot;
    if (active !== view || view.load !== controller) return;
    filesByTurn.clear();
    thread.replaceChildren();
    welcome.hidden = true;
    view.turn = turns.at(-1)?.number || 0;
    view.revision = snapshot.revision;
    view.saved = snapshot.saved;
    const pending = pendingTurns.get(view.id);
    if (pending?.expectedNumber && view.turn >= pending.expectedNumber) discardPendingTurn(view.id);
    let last;
    for (const saved of turns) last = appendSavedTurn(saved, view.id);
    last?.assistant.scrollIntoView({ block: "start" });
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
      paintPendingTurn(view.id);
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

function quoteBlock(source, english = false) {
  const block = element("blockquote");
  const byline = element("div", "", "source");
  const provenance = { user_confirmed: "用户已核对", user_selected: "用户选定的适用依据", user_correction: "用户更正（待核对）", post_operation_material: "本次操作后材料" };
  byline.append(element("span", [source.source, english ? "" : source.method, source.location,
    source.original_provenance === "user_correction" ? "来自用户更正" : "", provenance[source.provenance]].filter(Boolean).join(" · ")));
  if (source.url) byline.append(externalLink(english ? "Open source" : "打开网页", source.url));
  const index = /^F\d+$/.test(source.source_id || "") ? Number(source.source_id.slice(1)) - 1 : -1;
  const item = filesByTurn.get(source.turn)?.[index];
  if (item) byline.append(externalLink(english ? "Open attachment" : "查看附件", item.url));
  block.append(byline, element("p", source.quote));
  if (source.scope_quote && source.scope_quote !== source.quote) block.append(element("p", (english ? "Scope (original): " : "适用条件原文：") + source.scope_quote, "hint"));
  return block;
}

function evidenceKey(source) {
  return JSON.stringify([source.source, source.url, source.source_id, source.turn, source.quote,
    source.scope_quote, source.location, source.provenance, source.validity]);
}

function evidencePanel(id, number, english = false) {
  const node = element("details", "", "answer-evidence");
  const summary = element("summary", english ? "Sources" : "查看引用");
  const sources = element("section", "", "evidence-section");
  const list = element("ol", "", "evidence-list");
  sources.append(element("h3", english ? "Original evidence" : "引用原文"), list);
  node.append(summary, sources);
  const entries = new Map();
  return { node, summary, sources, entries,
    cite(records = []) {
      const refs = element("span", "", "inline-references");
      const seen = new Set();
      for (const source of records) {
        const key = evidenceKey(source);
        if (seen.has(key)) continue;
        seen.add(key);
        if (!entries.has(key)) {
          const item = element("li");
          const index = entries.size + 1;
          item.id = "evidence-" + id + "-" + number + "-" + index;
          item.tabIndex = -1;
          item.append(quoteBlock(source, english));
          list.append(item);
          entries.set(key, { item, index });
        }
        const { item, index } = entries.get(key);
        const link = element("a", "[" + index + "]", "reference-link");
        link.href = "#" + item.id;
        link.setAttribute("aria-label", (english ? "Read reference " : "查看引用 ") + index + "：" + (source.source || "原文"));
        link.addEventListener("click", event => {
          event.preventDefault();
          node.open = true;
          item.scrollIntoView({ block: "nearest" });
          item.focus({ preventScroll: true });
        });
        refs.append(link);
      }
      return refs;
    },
  };
}

function answerRows(items, evidence, seen) {
  const block = element("div", "", "answer-sections");
  // Prefer a specific topic label when a generic policy row repeats it.
  const ordered = [...items.filter(item => item.field !== "policy_terms"), ...items.filter(item => item.field === "policy_terms")];
  for (const item of ordered) {
    const section = element("section", "", "answer-section");
    section.dataset.field = item.field;
    const label = { policy_terms: "相关条款", action: "操作说明" }[item.field] || item.label;
    for (const value of item.values || []) {
      // A generic policy can repeat a specific topic, but equal values for
      // different fields (e.g. first and renewal prices) are distinct facts.
      const key = JSON.stringify([value.text, item.status, (value.sources || []).map(evidenceKey).sort()]);
      const fields = seen.get(key) || new Set();
      if (fields.has(item.field) || fields.has("policy_terms") || (item.field === "policy_terms" && fields.size)) continue;
      fields.add(item.field);
      seen.set(key, fields);
      const paragraph = element("p", value.text, "answer-paragraph");
      paragraph.append(evidence.cite(value.sources));
      section.append(paragraph);
    }
    if (!section.children.length) continue;
    section.prepend(element("h3", label + (item.status === "conflict" ? "（依据存在差异）" : "")));
    if (item.status === "conflict" && item.question) section.append(element("p", item.question, "answer-note"));
    block.append(section);
  }
  if (block.children.length === 1 && block.firstElementChild.dataset.field === "policy_terms") {
    block.firstElementChild.querySelector("h3").remove();
  }
  return block;
}

function webBlock(result) {
  const block = element("section", "", "web");
  if (result.status === "complete") {
    block.append(element("h3", "查到的网页"));
    if (result.queried_at) block.append(element("p", "查询于 " + new Date(result.queried_at).toLocaleString("zh-CN"), "hint"));
    const links = new Map();
    for (const part of result.results || []) for (const citation of part.citations || []) links.set(citation.url, citation.title);
    const list = element("ul", "", "process-sources");
    for (const [url, title] of links) {
      const row = element("li");
      row.append(externalLink(title || url, url));
      list.append(row);
    }
    if (list.children.length) block.append(list);
    if (result.note) block.append(element("p", result.note, "hint"));
  } else {
    block.append(element("p", result.message || "这次没找到可引用的公开条款。可以贴原文、页面截图或协议。"));
  }
  if (result.research) {
    const research = result.research;
    const queries = Array.isArray(research.queries) ? research.queries : [];
    const reads = Array.isArray(research.reads) ? research.reads : [];
    const details = element("section", "", "research-details");
    details.append(element("h3", `查找记录 · ${queries.length} 次搜索 · ${research.source_count || 0} 页正文`));
    if (queries.length) {
      const list = element("ol");
      for (const query of queries) {
        list.append(element("li", query.query + (query.status === "error" ? "（本次搜索未完成）" : "")));
      }
      details.append(list);
    }
    if (research.followed_links) details.append(element("p", `已继续查找页面中的 ${research.followed_links} 个相关链接。`, "hint"));
    const failed = reads.filter(item => item.status === "error");
    if (failed.length) {
      details.append(element("p", "以下页面未能读取：", "hint"));
      const list = element("ul");
      for (const item of failed) {
        const row = element("li");
        row.append(externalLink(item.url, item.url), element("span", " · " + item.message));
        list.append(row);
      }
      details.append(list);
    }
    if (research.uncovered_topics?.length) {
      details.append(element("p", "已读正文中仍未检索到相关内容：" + research.uncovered_topics.join("、") + "。这不表示相关条款不存在。", "hint"));
    }
    details.append(element("p", "关键词只用于选择继续查找的方向，是否适用仍以原文核对结果为准。", "hint"));
    block.append(details);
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

function estimateBlock(data, evidence, english = false) {
  const estimate = data.estimate;
  const block = element("div", "", "estimate");
  if (estimate.engine === "model_plan_decimal") {
    const purposes = { period_cost: "Cost for the requested period", cash_due: "Payment for this purchase",
      minimum_commitment: "Minimum payment commitment", remaining_due: "Outstanding payment", amortized: "Amortized cost, not a payment" };
    const coverage = { complete: "Total under the listed conditions", conditional: "Conditional estimate", subtotal: "Known subtotal" };
    block.append(element("h3", english ? purposes[estimate.purpose] : estimate.title),
      element("p", english ? coverage[estimate.coverage] : estimate.coverage_label),
      element("p", english ? estimate.amount.replace("元", "CNY") : estimate.amount, "amount"));
    if (estimate.months) block.append(element("p", english ? "Requested period: " + estimate.months + " month(s)"
      : "计划使用期间：" + estimate.months + " 个月", "hint"));
    const inputs = new Map((estimate.inputs || []).map(input => [input.id, input]));
    for (const [index, line] of (estimate.lines || []).entries()) {
      const row = element("div", "", "cost-line");
      const title = english && /[\u3400-\u9fff]/.test(line.label) ? "Item " + (index + 1) : line.label;
      const amount = english ? line.amount.replace("元", "CNY") : line.amount;
      const label = element("p", title + (english ? ": " : "：") + amount);
      if (evidence) label.append(evidence.cite(line.sources || []));
      row.append(label);
      const formula = line.expression.replace(/\b[a-z][a-z0-9_]*\b/g, name => inputs.get(name)?.value ?? name);
      row.append(element("p", (line.kind === "credit" ? "−(" + formula + ")" : formula) + " = " + amount, "hint"));
      block.append(row);
    }
    const notes = english ? [
      ...(estimate.assumptions || []).concat(estimate.unknowns || []).filter(note => !/[\u3400-\u9fff]/.test(note)),
      ...(estimate.coverage === "conditional" ? ["This estimate depends on the assumptions in the cited evidence."] : []),
      ...(estimate.coverage === "subtotal" ? ["Additional charges remain unresolved; this is only a known subtotal."] : []),
      "Each line is rounded to the currency's smallest unit before summing. Arithmetic checks do not independently verify the billing interpretation.",
      ...(estimate.purpose !== "remaining_due" ? ["This is not an outstanding account balance."] : []),
    ] : estimate.notes || [];
    for (const note of notes) block.append(element("p", note, "hint"));
    return block;
  }
  let title = "以首个计费月为例";
  if (data.duration_explicit) title = "计划使用 " + data.months + " 个月 · 费用测算";
  else if (estimate.months > 1) title = "按最低订阅期限测算";
  block.append(element("h3", title), element("p", estimate.amount, "amount"));
  if (estimate.months > 1) block.append(element("p", estimate.formula + " · 计费 " + estimate.months + " 个月", "hint"));
  for (const note of estimate.notes) block.append(element("p", note));
  if (estimate.extra_period) block.append(element("p", "如果多扣一期，累计 " + estimate.extra_period + "。"));
  return block;
}

function renderAnswer(body, data, id, number) {
  if (data.reply?.paragraphs?.length || (data.analysis_mode === "model" && Array.isArray(data.reply?.paragraphs))) {
    renderWrittenAnswer(body, data, id, number);
    return;
  }
  const nodes = [];
  const evidence = evidencePanel(id, number);
  const seen = new Map();
  const allRows = [...(data.facts || []), ...(data.task?.items || [])];
  const direct = data.direct_answer;
  const focus = data.presentation?.focus || "overview";
  const lead = data.presentation?.lead || (data.estimate ? "cost" : "terms");
  if (data.analysis_process?.length || data.search) nodes.push(analysisProcess(data.analysis_process, data.search));

  const main = element("section", "", "answer-brief");
  if (direct?.intro) main.append(element("p", direct.intro, "answer-intro"));
  else if (!direct && !data.estimate && !allRows.some(row => row.values?.length)) {
    main.append(element("p", "当前材料还不足以给出结论。", "answer-intro"));
  }
  const scope = Object.values(data.task?.scope || {}).filter(Boolean);
  if (!scope.length && data.service) scope.push(data.service);
  if (scope.length) main.append(element("p", scope.join(" · "), "answer-meta"));
  for (const notice of [data.scope_notice, data.material_notice, direct?.source_notice].filter(Boolean)) {
    main.append(element("p", notice, "answer-note"));
  }
  if (data.estimate && lead === "cost") main.append(estimateBlock(data, evidence));
  main.append(answerRows(direct?.items || allRows, evidence, seen));

  const cautions = data.cautions || [];
  const important = cautions.filter(caution => focus === "cost" || focus === "overview" || (caution.affects || []).includes("obligation"));
  if (important.length) {
    const section = element("section", "", "answer-cautions");
    section.append(element("h3", "需要留意"));
    const list = element("ul");
    for (const caution of important) {
      const row = element("li", caution.message);
      if (caution.evidence) row.append(evidence.cite([caution.evidence]));
      list.append(row);
    }
    section.append(list);
    main.append(section);
  }
  const questions = [...new Set([
    ...(direct?.next_steps || (!direct ? data.questions || [] : [])),
    ...(lead === "cost" && !data.estimate ? data.cost_questions || [] : []),
  ])];
  if (questions.length) {
    const section = element("section", "", "answer-followup");
    section.append(element("h3", "下一步"));
    if (questions.length === 1) section.append(element("p", questions[0]));
    else {
      const list = element("ul");
      for (const question of questions) list.append(element("li", question));
      section.append(list);
    }
    main.append(section);
  }
  nodes.push(main);

  // Details contain only additional values; the main reply is not rendered again.
  const additional = answerRows(allRows, evidence, seen);
  if (additional.children.length) {
    const section = element("section", "", "evidence-section");
    section.append(element("h3", "补充条款"), additional);
    evidence.node.append(section);
  }
  if (data.estimate && lead !== "cost") {
    const section = element("section", "", "evidence-section");
    section.append(estimateBlock(data, evidence));
    evidence.node.append(section);
  }
  const reviews = data.reviews || [];
  if (reviews.length || cautions.length) {
    const section = element("section", "", "evidence-section review-section");
    section.append(element("h3", "核对提取结果"),
      element("p", "请对照引用原文，确认服务、购买渠道和适用条件后再选择。", "hint"));
    for (const review of reviews) {
      const row = element("div", "", "review-item");
      const label = { policy_terms: "相关条款", action: "操作说明" }[review.field] || review.label;
      const title = element("p");
      title.append(element("strong", label), evidence.cite([review.evidence]));
      row.append(title);
      // Verbatim policy text already appears in the referenced original.
      if (review.value !== review.evidence.quote) row.append(element("p", review.value, "answer-paragraph"));
      row.append(reviewButton(body, id, number, review.evidence_id, review.replace ? "replace" : "confirm",
        review.replace ? "本项以这条依据为准" : "已对照原材料核对"));
      section.append(row);
    }
    for (const caution of cautions) {
      const row = element("div", "", "review-item");
      const message = element("p", caution.message);
      if (caution.evidence) message.append(evidence.cite([caution.evidence]));
      row.append(message, element("p", "影响范围：" + (caution.affects || ["cost"])
        .map(value => value === "cost" ? "费用测算" : "付款义务判断").join("、") + "。", "hint"));
      if (caution.id) row.append(reviewButton(body, id, number, caution.id, "dismiss_risk", "已核对：此条件不适用"));
      section.append(row);
    }
    evidence.node.append(section);
  }
  if (data.review_history?.length) {
    const audit = element("section", "", "evidence-section");
    audit.append(element("h3", "核对与更正记录"));
    for (const record of data.review_history) {
      const entry = element("div", "", "review-item");
      entry.append(element("p", { user_resolved_risk: "用户确认该风险不适用",
        user_selected_applicable_evidence: "用户选定适用依据，旧依据已归档", user_confirmed: "用户核对识别结果" }[record.action] || "核对记录"));
      for (const [label, source] of [
        ["核对的依据", record.record?.evidence],
        ["选定的依据", record.selected_record?.[2]],
        ...(record.superseded || []).map(old => ["此前依据（已归档）", old[2]]),
      ]) {
        if (!source) continue;
        const paragraph = element("p", label);
        paragraph.append(evidence.cite([source]));
        entry.append(paragraph);
      }
      audit.append(entry);
    }
    evidence.node.append(audit);
  }
  evidence.sources.hidden = !evidence.entries.size;
  if (evidence.entries.size || evidence.node.children.length > 2) {
    evidence.summary.textContent += evidence.entries.size ? " · " + evidence.entries.size + " 处引用" : "";
    nodes.push(evidence.node);
  }
  if (new URLSearchParams(location.search).get("diagnostics") === "1") {
    const diagnostic = element("details");
    diagnostic.append(element("summary", "验收诊断（无完整请求或密钥）"),
      element("pre", JSON.stringify(data.diagnostics || [], null, 2), "preview-text"));
    nodes.push(diagnostic);
  }
  body.replaceChildren(...nodes);
}

function calculationEvidence(calculations, sources, evidence, english) {
  const section = element("section", "", "evidence-section calculation-evidence");
  section.append(element("h3", english ? "Calculation details" : "计算依据"));
  const units = english ? { number: "", count: "", percent: "%" }
    : { CNY: "人民币元", USD: "美元", EUR: "欧元", GBP: "英镑", number: "", count: "", percent: "%", month: "个月", year: "年" };
  for (const calculation of calculations) {
    const row = element("section", "", "calculation-record");
    const label = element("h4", calculation.label || (english ? "Calculation" : "费用计算"));
    label.append(evidence.cite((calculation.source_ids || []).map(ref => sources?.[ref]).filter(Boolean)));
    row.append(label);
    if (calculation.status === "complete" && typeof calculation.result === "string"
        && /^-?\d+(?:\.\d+)?$/.test(calculation.result)) {
      const unit = units[calculation.unit] ?? calculation.unit ?? "";
      const expression = calculation.formula || calculation.expression || "";
      // Formulas and assumptions are public calculation records. They belong
      // with the citations, not in a second copy of the main answer.
      row.append(element("p", (english ? "Formula: " : "计算式：") + expression + " = "
        + calculation.result + (unit ? " " + unit : ""), "calculation-formula"));
      const assumptions = (calculation.assumptions || []).filter(value => typeof value === "string" && value.trim());
      if (assumptions.length) {
        row.append(element("p", english ? "Assumptions" : "计算前提", "hint"));
        const list = element("ul", "", "calculation-assumptions");
        for (const assumption of assumptions) list.append(element("li", assumption));
        row.append(list);
      }
    } else {
      row.append(element("p", calculation.status === "needs_confirmation"
        ? (english ? "Confirm the relevant extraction before calculating." : "确认相关识别结果后即可计算。")
        : (english ? "This calculation did not complete. See the reply for details." : "本次计算未完成，请查看回答中的说明。"), "answer-note"));
    }
    section.append(row);
  }
  return section;
}

function renderWrittenAnswer(body, data, id, number) {
  const reply = data.reply;
  const english = reply.language?.startsWith("en");
  const modelMode = data.analysis_mode === "model";
  const calculations = Array.isArray(data.calculations) ? data.calculations.filter(item => item && typeof item === "object") : [];
  const evidence = evidencePanel(id, number, english);
  const nodes = [];
  if (data.analysis_process?.length || data.search) nodes.push(analysisProcess(data.analysis_process, data.search));
  const main = element("section", "", "answer-brief answer-written");
  main.lang = reply.language || "zh-CN";
  for (const paragraph of reply.paragraphs) {
    const row = element("p", paragraph.text, "answer-paragraph");
    row.append(evidence.cite((paragraph.citations || []).map(ref => reply.sources?.[ref]).filter(Boolean)));
    main.append(row);
  }
  if (reply.follow_up) main.append(element("p", reply.follow_up, "answer-followup"));
  if (reply.status === "partial") main.append(element("p", english
    ? "Some parts of the draft did not pass the evidence checks and were omitted. Only the supported paragraphs are shown."
    : "部分回答未通过依据检查，已省略；当前展示的是通过检查的段落。", "answer-note"));
  if (data.search?.analysis?.status === "error" && Object.keys(reply.sources || {}).length) {
    main.append(element("p", english
      ? "Public pages were retrieved, but their analysis failed. This reply uses only the existing evidence."
      : "公开网页已读取，但本次条款分析失败；回答仅依据已有材料。", "answer-note"));
  }
  const partial = data.search?.research?.reads?.some(read => read.status === "error");
  if (partial) main.append(element("p", english
    ? "Some pages could not be read. This answer covers only the retrieved evidence."
    : "部分网页未能读取，回答仅覆盖已取得的资料。", "answer-note"));
  if (data.search?.analysis?.omitted?.some(item => item.reason === "analysis_budget")) {
    main.append(element("p", english ? "Only part of the retrieved pages was analyzed. Other source links remain in the search process."
      : "本轮仅分析了部分已读取页面，其他来源链接仍保留在分析过程中。", "answer-note"));
  }
  if (data.scope_notice || data.material_notice) main.append(element("p", english
    ? "The evidence scope has changed. Check the current references."
    : [data.scope_notice, data.material_notice].filter(Boolean).join(" "), "answer-note"));
  // Ordinary source reading needs no manual approval. Keep confirmation only
  // where it affects an account observation, correction, or requested calculation.
  const accountFields = new Set(["renewal_state", "entitlement", "entitlement_end", "obligation", "observed_at", "next_billing_at"]);
  const costFields = new Set(["first_price", "renewal_price", "cycle", "minimum", "auto_renewal", "cutoff", "after_cancel", "cost_input"]);
  const calculating = !modelMode && (data.calculation_status === "awaiting_confirmation"
    || data.estimate?.engine === "model_plan_decimal"
    || (data.presentation?.focus === "cost" && data.duration_explicit === true));
  const calculationReviewIds = Array.isArray(data.calculation_review_ids) ? new Set(data.calculation_review_ids) : null;
  const awaitingSources = calculations.filter(item => item.status === "needs_confirmation")
    .flatMap(item => (item.source_ids || []).map(ref => reply.sources?.[ref]).filter(Boolean));
  const calculationReview = review => modelMode && review.evidence?.requires_review
    && /模型读图|模型读文档/.test(review.evidence.method || "")
    && awaitingSources.some(source => (source.id && (source.id === review.evidence_id || source.id === review.evidence.id))
      || evidenceKey(source) === evidenceKey(review.evidence));
  const reviews = (data.reviews || []).filter(review => accountFields.has(review.field)
    || (calculating && costFields.has(review.field) && (calculationReviewIds === null || calculationReviewIds.has(review.evidence_id)))
    || calculationReview(review)
    || review.replace
    || ["user_correction", "post_operation_material"].includes(review.evidence?.provenance));
  const hasObligation = data.task?.items?.some(item => item.field === "obligation" && item.values?.length);
  const actionableCautions = (data.cautions || []).filter(caution => caution.id
    && (calculating || (hasObligation && caution.affects?.includes("obligation"))));
  if (reviews.length || actionableCautions.length) {
    const section = element("section", "", "answer-followup review-section");
    section.append(element("h3", english ? "Confirm the relevant evidence" : calculating || reviews.some(calculationReview) ? "用于测算的数据" : "页面识别结果"));
    for (const review of reviews) {
      const row = element("div", "", "review-item");
      const label = element("p", english ? review.field.replaceAll("_", " ") : review.label);
      if (review.field === "cost_input") label.append(document.createTextNode("：" + review.value));
      label.append(evidence.cite([review.evidence]));
      row.append(label, reviewButton(body, id, number, review.evidence_id, review.replace ? "replace" : "confirm",
        english ? (review.replace ? "Use this evidence" : "Confirm extraction")
          : review.replace ? "选用这条依据" : "识别正确"));
      section.append(row);
    }
    for (const caution of actionableCautions) {
      const row = element("div", "", "review-item");
      const note = element("p", english ? "A condition affects this conclusion." : caution.message);
      if (caution.evidence) note.append(evidence.cite([caution.evidence]));
      row.append(note, reviewButton(body, id, number, caution.id, "dismiss_risk",
        english ? "This condition does not apply" : "已核对：此条件不适用"));
      section.append(row);
    }
    main.append(section);
  }
  if (data.review_history?.length) {
    const audit = element("section", "", "evidence-section review-history");
    audit.append(element("h3", english ? "Evidence updates" : "依据更新记录"));
    for (const record of data.review_history) {
      const text = english ? { user_resolved_risk: "A condition was marked inapplicable.",
        user_selected_applicable_evidence: "Applicable evidence was selected; earlier evidence is archived.",
        user_confirmed: "An extraction was confirmed." }[record.action]
        : { user_resolved_risk: "用户确认该条件不适用", user_selected_applicable_evidence: "用户选定适用依据，旧依据已归档",
          user_confirmed: "用户核对识别结果" }[record.action];
      const row = element("p", text || (english ? "Evidence updated." : "依据已更新"));
      row.append(evidence.cite([record.record?.evidence, record.selected_record?.[2],
        ...(record.superseded || []).map(entry => entry[2])].filter(Boolean)));
      audit.append(row);
    }
    evidence.node.append(audit);
  }
  // A failed editor still preserves every source, without displaying its raw
  // extraction as a successful answer or hiding useful conclusions in details.
  if (!modelMode && data.estimate?.engine === "model_plan_decimal") main.append(estimateBlock(data, evidence, english));
  if (reply.status !== "complete") {
    evidence.cite(Object.values(reply.sources || {}));
    if (!modelMode && data.estimate && data.estimate.engine !== "model_plan_decimal") {
      if (english) main.append(element("p", "Cost example from the first billing period: "
        + data.estimate.amount.replace("元", "CNY") + " over " + data.estimate.months
        + " month(s). This is not an outstanding account balance.", "answer-paragraph"));
      else main.append(estimateBlock(data));
    }
  }
  if (calculations.length) {
    evidence.node.append(calculationEvidence(calculations, reply.sources, evidence, english));
    evidence.summary.textContent = english ? "Sources and calculations" : "查看引用与计算";
  }
  nodes.push(main);
  evidence.sources.hidden = !evidence.entries.size;
  if (evidence.entries.size || data.review_history?.length || calculations.length) {
    if (evidence.entries.size) evidence.summary.textContent += " · " + evidence.entries.size + (english ? " references" : " 处引用");
    nodes.push(evidence.node);
  }
  body.replaceChildren(...nodes);
}

function reviewButton(body, id, number, evidenceId, action, label) {
  const button = element("button", label, "secondary");
  button.type = "button";
  button.dataset.reviewTurn = String(number);
  button.disabled = id !== active.id || number !== active.turn;
  button.addEventListener("click", async () => {
    if (conversationBusy() || active.id !== id || number !== active.turn) return;
    const question = action === "dismiss_risk" ? "确认已检查适用条件，且这项风险不适用于当前订阅？这会影响费用判断。"
      : action === "replace" ? "确认这条依据属于同一服务、购买渠道和本次任务，并已核对原文？选定后将替换本项其他依据，旧记录仍保留。"
      : "确认这条依据属于同一服务、购买渠道和本次任务，并已对照原材料核对？这只表示你认可识别结果，系统没有独立验证账户。";
    if (!window.confirm(question)) return;
    pendingChats.add(id);
    updateComposer();
    renderDraft();
    try {
      const result = await post("/api/confirm", { conversation_id: id, turn: number, revision: active.revision,
        confirmed: true, decisions: [{ evidence_id: evidenceId, action }] });
      if (active.id === id) { active.revision = result.revision; await restoreConversation(active); }
    } catch (error) {
      if (active.id === id) {
        const current = active;
        if (error.status === 409) await restoreConversation(current);
        if (active === current) errorMessage(error.message);
      }
    } finally {
      pendingChats.delete(id);
      if (active.id === id) { updateComposer(); renderDraft(); }
    }
  });
  return button;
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
  user.hidden = !text.trim() && !files.length;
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
  const updateKind = document.querySelector("#update-kind").value;
  const scope = Object.fromEntries(["service", "channel", "plan"].map(key => [key, document.querySelector("#scope-" + key).value.trim()]));
  const turn = appendTurn(text, files, model.label);
  const pending = element("p", "正在本机准备发送预览…");
  pending.dataset.pending = "";
  turn.body.append(pending);
  turn.assistant.scrollIntoView({ block: "nearest" });
  updateComposer();
  renderDraft();
  try {
    const attachments = await Promise.all(files.map(encodeAttachment));
    if (active !== view) return;
    const preview = await post("/api/preview", {
      conversation_id: id, after_turn: view.turn, revision: view.revision, message: text, attachments, model_id: model.id,
      update_kind: updateKind, scope,
    });
    if (active !== view) {
      await post("/api/preview/cancel", { preview_id: preview.preview_id });
      return;
    }
    view.preview = new AbortController();
    if (!await previewDialog(preview, view.preview.signal) || active !== view) {
      await post("/api/preview/cancel", { preview_id: preview.preview_id });
      turn.user.remove(); turn.assistant.remove();
      if (active === view) welcome.hidden = Boolean(thread.children.length);
      return;
    }
    pending.textContent = "正在提交已确认的材料…";
    const started = await post("/api/chat/start", { preview_id: preview.preview_id, consent: true, model_id: model.id });
    // The accepted message owns separate attachment URLs. Clearing the composer
    // must not revoke images that are now visible in the conversation.
    const sentFiles = files.map(file => ({ ...file, url: URL.createObjectURL(file.file) }));
    discardPendingTurn(id);
    turn.user.remove(); turn.assistant.remove();
    const record = { text, files: sentFiles, modelLabel: model.label, updateKind, scope,
      expectedNumber: view.turn + 1, status: "running", message: "正在准备分析…", events: [] };
    pendingTurns.set(id, record);
    runningJobs.set(id, { job_id: started.job_id, status: "running", message: record.message, expectedNumber: record.expectedNumber });
    storeJobs();
    if (active === view) {
      clearDraft();
      document.querySelector("#update-kind").value = "supplement";
      for (const field of document.querySelectorAll("#task-inputs input")) field.value = "";
    }
    paintPendingTurn(id);
    updateComposer();
    await monitorAnalysis(id);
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
    if (!runningJobs.has(id)) pendingChats.delete(id);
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
document.querySelector("#delete-chat").addEventListener("click", async () => {
  if (conversationBusy()) return;
  const view = active;
  if (!window.confirm("删除这段会话、附件和上下文？删除后无法恢复。")) return;
  pendingChats.add(view.id);
  updateComposer();
  try {
    await post("/api/conversations/delete", { conversation_id: view.id, revision: view.revision });
    discardPendingTurn(view.id);
    if (active === view) openConversation("");
    loadHistory();
  } catch (error) {
    if (active === view) errorMessage(error.message);
  } finally {
    pendingChats.delete(view.id);
    updateComposer();
  }
});
historyToggle.addEventListener("click", () => expandHistory(historyToggle.getAttribute("aria-expanded") === "false"));
for (const control of [document.querySelector("#history-close"), historyBackdrop]) {
  control.addEventListener("click", () => expandHistory(false, true));
}
document.querySelector("#open-model-settings").addEventListener("click", () => expandHistory(false));
mobileLayout.addEventListener("change", () => expandHistory(false));
document.addEventListener("keydown", (event) => {
  if (historyPanel.dataset.open !== "true" || document.querySelector("dialog[open]")) return;
  if (event.key === "Escape") { event.preventDefault(); expandHistory(false, true); }
  if (event.key === "Tab") {
    const controls = Array.from(historyPanel.querySelectorAll("button:not(:disabled), a[href]")).filter(control => control.getClientRects().length);
    const first = controls[0], last = controls.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  }
});
window.addEventListener("popstate", () => openConversation(locationConversation(), false));
window.addEventListener("focus", loadHistory);

openConversation(locationConversation(), false);
loadHistory();
loadSetup();
for (const [id, job] of runningJobs) {
  pendingTurns.set(id, { text: "", files: [], status: "running", message: job.message,
    expectedNumber: job.expectedNumber, events: [] });
  paintPendingTurn(id);
  monitorAnalysis(id);
}

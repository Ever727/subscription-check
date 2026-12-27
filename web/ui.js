export const EMPTY_SCOPE = { service: "", region: "", channel: "", plan: "", topics: [], domains: [], web: false };
export const MiB = 1024 * 1024;

export function scopeFrom(data, demo) {
  const value = key => String(data.get(key) || "").trim();
  function list(key) {
    const items = [...new Set(value(key).split(/[,，、\n]/).map(s => s.trim()).filter(Boolean))];
    if (items.length > 8) throw Error("每栏最多可填 8 项。");
    return items;
  }
  const web = !demo && data.has("web");
  const scope = {
    service: value("service"), region: value("region"), channel: value("channel"), plan: value("plan"),
    web, topics: web ? list("topics") : [], domains: web ? list("domains") : []
  };
  if (web && !scope.service) throw Error("请填写要查询的公开服务名。");
  return scope;
}

export function scopeLabel(scope) {
  return [scope.service, scope.region, scope.channel, scope.plan].filter(Boolean).join(" · ");
}

export function withoutWeb(scope) {
  const {service="", region="", channel="", plan=""} = scope;
  return { service, region, channel, plan, web:false, topics:[], domains:[] };
}

export function draftBody(session, data, scope, demo, hasAttachments=false) {
  const message = data.get("message").trim(), mode = data.get("mode");
  if (!message && !hasAttachments) throw Error("请先输入问题或添加材料。");
  if (session.legacy) throw Error("旧版记录只供查阅，请新建会话继续。");
  if (mode === "correction") throw Error("请先在记忆面板确认更正。");
  const task = session.tasks[session.active_task];
  const selected = mode === "switch" ? [] : data.getAll("selected_turn").map(Number);
  const corrections = data.getAll("selected_correction").filter(id =>
    session.events.some(e => e.id === id && e.action === "correct" && e.active &&
      e.task_id === session.active_task && selected.includes(e.turn)));
  const body = {
    id:session.id, revision:session.revision, message, mode, demo, scope,
    task_id:session.active_task, task_revision:task.revision,
    history_selection:selected, correction_selection:corrections
  };
  if (mode === "after") {
    if (!selected.length) throw Error("请勾选同一订阅的历史轮次。");
    if (!data.has("same")) throw Error("请确认这是同一订阅的操作后页面。");
    body.same_subscription = true;
    body.later_observation = data.has("later");
  }
  return body;
}

export function validateFiles(files) {
  if (files.length > 5) throw Error("每轮最多添加 5 份材料，PDF 每页计一份。");
  if (files.some(x => x.file.size > 8 * MiB)) throw Error("处理后单份材料不可超过 8 MiB，请先裁剪图片。");
  if (files.reduce((n,x) => n + x.file.size, 0) > 20 * MiB) throw Error("本轮材料合计超过 20 MiB，请移除部分材料。");
}

export function attachmentPayload(item, dataURL) {
  const {file, page} = item;
  if (file.name !== "attachment.png" && !/^attachment\.(txt|docx)$/.test(file.name))
    throw Error("请先处理附件。");
  const data = dataURL.slice(dataURL.indexOf(",") + 1);
  return {name:file.name, data, ...(page ? {page} : {})};
}

export const $ = id => document.getElementById(id);
export function el(tag, text = "", cls = "") {
  const e = document.createElement(tag);
  e.className = cls;
  e.textContent = text;
  return e;
}
export function action(text, fn, cls = "") {
  const b = el("button", text, cls);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
}
export function group(label) {
  const details = el("details");
  details.append(el("summary",label));
  return details;
}
export function setupDialog(dialog, title) {
  dialog.replaceChildren();
  const h = el("h2",title);
  h.id = dialog.id + "-title";
  h.tabIndex = -1;
  h.autofocus = true;
  dialog.append(h);
  dialog.returnValue = "";
}
export function decision(dialog, signal) {
  return new Promise(resolve => {
    const abort = () => dialog.close("cancel");
    if (signal?.aborted) return resolve("cancel");
    dialog.addEventListener("close", () => {
      signal?.removeEventListener("abort",abort);
      dialog.replaceChildren();
      resolve(signal?.aborted ? "cancel" : dialog.returnValue);
    }, {once:true});
    signal?.addEventListener("abort",abort,{once:true});
    dialog.showModal();
  });
}

const paths = {
  plus:"M12 5v14m-7-7h14", x:"m6 6 12 12M18 6 6 18", menu:"M3 6h18M3 12h18M3 18h18",
  monitor:"M5 4h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M12 17v4m-4 0h8",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  bookmark:"M6 20V5q0-2 2-2h8q2 0 2 2v15l-6-4z",
  settings:"M3 7h5m4 0h9M3 17h10m4 0h4M8 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  shield:"M12 2q4 3 8 3v7q0 6-8 10-8-4-8-10V5q4 0 8-3M8.5 12 11 14.5l5-5",
  trash:"M3 6h18M9 6V3h6v3m-10 0 1 13q0 2 2 2h8q2 0 2-2l1-13M10 10v7m4-7v7",
  clip:"M20 11 11 20a6 6 0 0 1-8-8l9-9a4.3 4.3 0 0 1 6 6l-9 9a2.1 2.1 0 0 1-3-3l8-8",
  globe:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3q-8 9 0 18 8-9 0-18",
  arrow:"M12 20V4m-7 7 7-7 7 7", insert:"M18 5 6 17m0-9v9h9",
  stop:"M6 6h12v12H6z", chat:"M5 4h14q2 0 2 2v9q0 2-2 2h-9l-6 4v-4q-1 0-1-2V6q0-2 2-2",
  book:"M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14",
  down:"m6 9 6 6 6-6"
};
export function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns,"svg");
  for (const [key,v] of Object.entries({viewBox:"0 0 24 24",fill:"none", stroke:"currentColor",
    "stroke-linecap":"round", "stroke-linejoin":"round","stroke-width":"1.8",class:"icon","aria-hidden":"true"}))
    svg.setAttribute(key,v);
  const path = document.createElementNS(ns,"path");
  path.setAttribute("d",paths[name]);
  svg.append(path);
  return svg;
}

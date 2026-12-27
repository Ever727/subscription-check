import { $, action, decision, el, group, setupDialog, scopeLabel } from "./ui.js";

// Image processing uses local canvas pixels only. The caller owns the draft.
const node = el;

function button(label) {
  const result = node("button", label, "secondary");
  result.type = "button";
  return result;
}

export async function editImage(file, signal, page) {
  if (signal?.aborted) return null;
  const bitmap = await createImageBitmap(file);
  if (signal?.aborted) { bitmap.close(); return null; }
  if (!bitmap.width || !bitmap.height || bitmap.width * bitmap.height > 40_000_000) {
    bitmap.close();
    throw new Error("图片尺寸无效或过大，请先裁剪图片。");
  }
  const dialog = node("dialog", "", "privacy-dialog");
  const canvas = node("canvas", "", "redaction-canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.setAttribute("aria-label", "截图遮盖画布，用鼠标或触摸拖出实色矩形");
  const context = canvas.getContext("2d");
  if (!context) {
    bitmap.close();
    throw new Error("无法处理图片，请检查浏览器的画布支持。");
  }
  const rectangles = [];
  let start = null;
  let pending = null;
  const undo = button("撤销上一次遮盖");
  const cancel = button("取消添加");
  const accept = button("使用这张处理后的图片");
  accept.className = "primary";
  const hint = node("p", "拖出黑色矩形遮盖账号、手机号或订单号。检查遮盖效果后，导出处理后的图片。", "hint");
  const status = node("p", "", "hint");
  status.setAttribute("aria-live", "polite");
  const scroll = node("div", "", "canvas-scroll");
  scroll.append(canvas);
  const actions = node("div", "", "dialog-actions");
  actions.append(undo, cancel, accept);
  const title = page ? "遮盖 PDF 第 " + page + " 页的私人信息" : "先遮盖截图中的私人信息";
  dialog.setAttribute("aria-label", title);
  dialog.append(node("h2", title), hint, scroll, status, actions);
  document.body.append(dialog);
  function redraw() {
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0);
    context.fillStyle = "#000000";
    for (const rect of [...rectangles, ...(pending ? [pending] : [])]) {
      const x = Math.floor(Math.min(rect.x1, rect.x2));
      const y = Math.floor(Math.min(rect.y1, rect.y2));
      context.fillRect(x, y, Math.ceil(Math.abs(rect.x2 - rect.x1)) + 1, Math.ceil(Math.abs(rect.y2 - rect.y1)) + 1);
    }
    undo.disabled = !rectangles.length;
    status.textContent = "已遮盖 " + rectangles.length + " 处。";
  }
  function point(event) {
    const bounds = canvas.getBoundingClientRect();
    return { x: Math.max(0, Math.min(canvas.width, (event.clientX - bounds.left) * canvas.width / bounds.width)),
             y: Math.max(0, Math.min(canvas.height, (event.clientY - bounds.top) * canvas.height / bounds.height)) };
  }
  canvas.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || start || accept.disabled) return;
    start = { ...point(event), pointerId: event.pointerId };
    accept.disabled = true;
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", (event) => {
    if (event.pointerId !== start?.pointerId) return;
    const end = point(event);
    pending = { x1: start.x, y1: start.y, x2: end.x, y2: end.y };
    redraw();
  });
  function finish(event) {
    if (event.pointerId !== start?.pointerId) return;
    if (event.type === "pointerup") {
      const end = point(event);
      if (Math.abs(end.x - start.x) >= 1 && Math.abs(end.y - start.y) >= 1) rectangles.push({x1: start.x, y1: start.y, x2: end.x, y2: end.y});
    }
    start = pending = null;
    accept.disabled = false;
    redraw();
  }
  canvas.addEventListener("pointerup", finish);
  canvas.addEventListener("pointercancel", finish);
  canvas.addEventListener("lostpointercapture", finish);
  undo.addEventListener("click", () => { rectangles.pop(); redraw(); });
  redraw();
  return new Promise((resolve, reject) => {
    let result = null;
    const abort = () => dialog.close();
    cancel.addEventListener("click", () => dialog.close());
    accept.addEventListener("click", () => {
      accept.disabled = true;
      undo.disabled = true;
      canvas.toBlob((blob) => {
        if (!dialog.open || signal?.aborted) return;
        if (!blob) { reject(new Error("图片处理失败，请重新添加。")); dialog.close(); return; }
        result = new File([blob], "attachment.png", { type: "image/png" });
        dialog.close();
      }, "image/png");
    });
    dialog.addEventListener("close", () => {
      signal?.removeEventListener("abort", abort);
      bitmap.close(); dialog.remove(); resolve(signal?.aborted ? null : result);
    }, { once: true });
    signal?.addEventListener("abort", abort, { once: true });
    dialog.showModal();
  });
}

export function showMaterial(item) {
  const block = el("section", "", "material");
  block.append(el("strong",item.label + (item.page ? " · PDF 第 " + item.page + " 页" : "")));
  if (item.url) block.append(el("small",item.url));
  if (item.retrieval === "exa") block.append(el("small","来源为 Exa 提供的网页副本，可能与实时页面有差异。"));
  if (item.retrieved_at) block.append(el("small","取得于 " + item.retrieved_at));
  if (item.truncated) block.append(el("small","只读取了部分页面。"));
  if (item.kind === "image" && item.content.startsWith("data:image/png;base64,")) {
    const image = el("img");
    image.alt = "处理后图片";
    image.src = item.content;
    block.append(image);
  } else if (["text","web","correction","user"].includes(item.kind) && typeof item.content === "string") {
    block.append(el("p",item.content,"copy"));
    if (item.kind === "correction") {
      const place = item.region || (Number.isInteger(item.offset) ? "第 "+(item.offset+1)+" 字" : "");
      if (item.corrects) block.append(el("small","更正 "+item.corrects+(place?" · "+place:"")));
      if (item.basis) block.append(el("small","依据 · " + item.basis));
    }
  } else throw Error("材料无法预览，请检查后重试。");
  return block;
}

export const MODES = {normal:"提问",after:"操作后页面 · 已确认同一订阅",correction:"更正识别",switch:"新任务 · 与之前的证据隔离"};

const FACT_STATE = {active:"当前采用",uncertain:"待核实",disputed:"有冲突",superseded:"已停用"};

export function memorySection(memory, tools) {
  const box = el("section","","memory-list");
  const scope = scopeLabel(memory.scope || {});
  if (scope) box.append(el("p",(tools ? "任务范围 · " : "获准历史的订阅范围 · ")+scope,"note"));
  const summary = memory.summary?.text ?? memory.summary;
  if (typeof summary === "string" && summary) box.append(el("p",summary,"copy"));
  for (const fact of memory.facts || []) {
    const row = el("section","","memory-fact");
    const state=tools?.state?.(fact) || FACT_STATE[fact.status] || "待核实";
    row.append(el("span",state,"badge"),el("p",fact.statement));
    if (tools) tools.row(row,fact);
    else row.append(el("small","依据 · " + fact.sources.join("、")));
    box.append(row);
  }
  if (memory.open_questions?.length) {
    box.append(el("h3","尚待核实"));
    for (const item of memory.open_questions) box.append(el("p",item.text ?? item));
  }
  return box;
}

function previewMaterials(body,p) {
  const direct = new Set(p.access?.direct);
  const partial = new Set(p.access?.partial);
  const available = new Set(p.access?.on_demand);
  if (!p.demo) body.append(el("p","本轮已选内容可用于初答、独立核验和修订。按需回读的材料可能在后续请求中发送。","note"));
  const historical = group("授权历史 · " + p.history.length + " 轮，展开核对");
  for (const item of p.documents) {
    const holder = item.turn === p.number ? body : historical;
    const kind = partial.has(item.id) ? "先发部分，余下按需" : direct.has(item.id) ? "直接使用" :
      available.has(item.id) ? "按需回读" : "可供本轮使用";
    const title = item.id + " · 第 " + item.turn + " 轮 · " + item.label;
    const source = showMaterial({...item,label:title});
    source.prepend(el("span",kind,"badge"));
    holder.append(source);
  }
  if (historical.querySelector(".material")) body.append(historical);
  else body.append(el("p","本轮未携带历史原件。","note"));
  const memo = memorySection(p.memory || {});
  if (memo.childElementCount) body.append(el("h3","本轮携带的记忆"),memo);
}

export function previewDialog(p, saved, signal) {
  const dialog = $("preview");
  setupDialog(dialog, "本轮发送预览");
  const body = el("div","","dialog-body");
  const web = !p.demo && (p.scope.web || p.scope.auto);
  const h = text => el("h3",text);
  const note = text => el("p",text,"note");
  if (p.demo) {
    body.append(h("本机演练 · 模拟数据"),note(p.recipient),
      note("仅回放固定的会员计费示例，所有内容留在本机。"));
  } else {
    if (p.cloud_mode) body.append(note(p.cloud_mode==="personal"
      ? "使用个人密钥，模型调用由你的服务商账户付费。确认发送并启动分析会消耗一轮个人额度。"
      : "使用团队提供的模型，费用由项目组承担。确认发送并启动分析会消耗一轮团队额度。"));
    body.append(h("主模型 · "+p.model),note(p.recipient),
      h("审查模型 · "+p.review_model),note(p.review_recipient));
    if (p.fast_review) body.append(note("独立复核整稿时关闭深度思考，主答仍按已选推理强度运行。"));
  }
  for (const text of p.notices || []) body.append(el("p",text,"gap"));
  body.append(h("本轮材料 · " + MODES[p.mode]));
  if (!p.documents.some(d=>d.turn===p.number && d.kind==="user")) body.append(el("p",p.message,"copy"));
  if (p.mode === "after") body.append(note(p.later_observation ?
    "已确认本次页面晚于所选历史中的状态记录。" : "尚未确认状态记录的先后顺序。"));
  if (scopeLabel(p.scope)) body.append(note("订阅范围 · " + scopeLabel(p.scope)));
  previewMaterials(body,p);
  if (web && p.scope.auto) {
    body.append(h("按需联网"),
      note("发送后，模型会判断是否需要补查。每次搜索前都会展示完整搜索词，经你确认后才发给搜索服务。拒绝或超时后，模型会用已有材料继续分析。"),
      note(p.search_recipient));
    if (p.scope.seed_links?.length) {
      body.append(note("模型可以申请读取以下链接，首次访问每个域名前会请你确认。"));
      for (const url of p.scope.seed_links) body.append(el("p",url,"copy"));
    }
  } else if (web) {
    body.append(h("发给搜索服务"), note(p.search_recipient),
      el("p",[p.scope.service,p.scope.region,p.scope.channel,p.scope.plan,...p.scope.topics].filter(Boolean).join(" · "),"copy"),
      note("允许用以上公开字段的组合或对应英文查询。搜索服务不会收到聊天内容和附件。新增主题需再次确认。"),
      h("读取公开网页"));
    body.append(el("p",p.scope.domains.join("、") || "尚未授权域名"));
    for (const url of p.scope.seed_links || []) body.append(el("p",url,"copy"));
    body.append(note("可读取这些域名的公开页面，正文交给 " + p.model + " 核对。新域名需另行确认。"));
  } else body.append(note("不调用外部搜索服务，也不访问公开网站。"));
  body.append(h(p.storage_notice ? "试用会话" : "本机存储"),
    note(p.storage_notice || (saved || p.autosave
      ? "分析完成后，材料、答复与上下文会自动保存在这台电脑，可从侧栏继续或删除。"
      : "临时会话，空闲 60 分钟清除，累计材料上限 50 MiB。")));
  const b = p.budget;
  body.append(h(p.demo ? "模拟用量 · 不产生费用" : "用量限制 · 可能产生服务商费用"),
    note((b.revision_extension > 0 ? "本轮默认最多 " : "本轮最多 ") + b.calls + " 次模型请求，每次输出最多 " + b.output_tokens +
    " tokens、超时 " + b.request_seconds + " 秒。累计用量达到 " + b.total_tokens +
    " tokens 或用量缺失即停止后续请求。本轮限时 " + b.seconds + " 秒，不自动重试。"));
  if (b.revision_extension > 0) body.append(note("只有需要修订且剩余次数不足时，才会另行询问是否追加最多 " +
    b.revision_extension + " 次模型请求，仅用于修订和复审。未经你同意不会追加。"));
  if (web) body.append(note("最多搜索 " + b.searches + " 次、读取 " + b.pages + " 个页面，网络请求共 " + b.http_requests + " 次。"));
  const label = el("label","","tick"), consent = el("input");
  consent.type = "checkbox";
  label.append(consent,p.demo ? "我已核对以上内容，开始本机演练" : "我已核对材料、接收方与用量限制，同意按上述范围发送");
  const controls = el("div","","actions");
  controls.append(action("返回修改",()=>dialog.close("back")));
  if (web) controls.append(action("仅分析所选材料",()=>dialog.close("narrow")));
  const send = action(p.demo ? "开始演练" : "确认发送并分析",()=>{
    if (consent.checked && !consent.disabled) dialog.close("send");
  },"solid");
  controls.append(send);
  dialog.append(body,label,controls);
  consent.disabled = send.disabled = true;
  consent.onchange = () => { send.disabled = consent.disabled || !consent.checked; };
  const images = [...body.querySelectorAll("img")];
  Promise.all(images.map(img=>img.decode())).then(() => { consent.disabled = false; })
    .catch(() => { label.textContent = "图片无法显示，请返回修改。"; });
  const timer = setTimeout(()=>dialog.close("expired"),p.expires_in * 1000);
  return decision(dialog, signal).finally(()=>clearTimeout(timer));
}

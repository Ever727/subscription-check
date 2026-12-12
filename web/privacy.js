// Originals stay in this browser. Only flattened, approved PNGs enter the draft.
function node(tag, text = "", cls = "") {
  const result = document.createElement(tag);
  result.textContent = text;
  result.className = cls;
  return result;
}

function button(label) {
  const result = node("button", label, "secondary");
  result.type = "button";
  return result;
}

export async function editImage(file, signal) {
  const bitmap = await createImageBitmap(file);
  if (signal?.aborted) { bitmap.close(); return null; }
  if (!bitmap.width || !bitmap.height || bitmap.width * bitmap.height > 40_000_000) {
    bitmap.close();
    throw new Error("图片过大，请先截取与订阅有关的页面。");
  }
  const dialog = node("dialog", "", "privacy-dialog");
  const canvas = node("canvas", "", "redaction-canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.setAttribute("aria-label", "截图遮盖画布，用鼠标或触摸拖出实色矩形");
  const context = canvas.getContext("2d");
  const rectangles = [];
  let start = null;
  let pending = null;
  const undo = button("撤销上一次遮盖");
  const cancel = button("取消添加");
  const accept = button("使用这张处理后的图片");
  accept.className = "primary";
  const hint = node("p", "在账号、手机号、订单号等位置拖出黑色块。请保留服务、购买渠道、状态文字和必要日期。处理在本浏览器中完成。", "hint");
  const status = node("p", "", "hint");
  status.setAttribute("aria-live", "polite");
  const scroll = node("div", "", "canvas-scroll");
  scroll.append(canvas);
  const actions = node("div", "", "dialog-actions");
  actions.append(undo, cancel, accept);
  dialog.append(node("h2", "先遮盖截图中的私人信息"), hint, scroll, status, actions);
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
    status.textContent = "已遮盖 " + rectangles.length + " 处；发送前还会再次预览。";
  }
  function point(event) {
    const bounds = canvas.getBoundingClientRect();
    return { x: Math.max(0, Math.min(canvas.width, (event.clientX - bounds.left) * canvas.width / bounds.width)),
             y: Math.max(0, Math.min(canvas.height, (event.clientY - bounds.top) * canvas.height / bounds.height)) };
  }
  canvas.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    start = point(event);
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!start) return;
    const end = point(event);
    pending = { x1: start.x, y1: start.y, x2: end.x, y2: end.y };
    redraw();
  });
  function finish(event) {
    if (start && event.type === "pointerup") {
      const end = point(event);
      if (Math.abs(end.x - start.x) >= 1 && Math.abs(end.y - start.y) >= 1) rectangles.push({x1: start.x, y1: start.y, x2: end.x, y2: end.y});
    }
    start = pending = null;
    redraw();
  }
  canvas.addEventListener("pointerup", finish);
  canvas.addEventListener("pointercancel", finish);
  undo.addEventListener("click", () => { rectangles.pop(); redraw(); });
  redraw();
  return new Promise((resolve, reject) => {
    let result = null;
    const abort = () => dialog.close();
    cancel.addEventListener("click", () => dialog.close());
    accept.addEventListener("click", () => {
      accept.disabled = true;
      canvas.toBlob((blob) => {
        if (!blob) { reject(new Error("图片处理失败，请重新添加。")); dialog.close(); return; }
        result = new File([blob], "attachment.png", { type: "image/png" });
        dialog.close();
      }, "image/png");
    });
    dialog.addEventListener("close", () => {
      signal?.removeEventListener("abort", abort);
      bitmap.close(); dialog.remove(); resolve(result);
    }, { once: true });
    signal?.addEventListener("abort", abort, { once: true });
    dialog.showModal();
  });
}

function blobURL(data) {
  const [header, payload] = data.split(",", 2);
  const bytes = Uint8Array.from(atob(payload), char => char.charCodeAt(0));
  return URL.createObjectURL(new Blob([bytes], { type: header.match(/^data:([^;]+)/)?.[1] || "application/octet-stream" }));
}

export function previewDialog(preview, signal) {
  if (signal?.aborted) return Promise.resolve(false);
  const dialog = node("dialog", "", "privacy-dialog send-preview");
  const urls = [];
  const heading = node("h2", "确认这次发送的内容");
  heading.id = "send-preview-title";
  heading.tabIndex = -1;
  heading.setAttribute("autofocus", "");
  dialog.setAttribute("aria-labelledby", heading.id);
  const body = node("div", "", "preview-body");
  body.tabIndex = 0;
  body.setAttribute("role", "region");
  body.setAttribute("aria-label", "接收方和发送内容");
  dialog.append(heading, body);
  body.append(node("p", "接收方：" + preview.recipient), node("p", "模型：" + preview.model));
  if (preview.web_recipient) {
    body.append(node("p", "网页查询服务：" + preview.web_recipient));
    if (preview.web_model) body.append(node("p", "网页查询模型：" + preview.web_model));
  }
  body.append(node("p", preview.storage_notice || "会话内容和分析结果自动保存在这台电脑，可从历史会话继续或删除。", "hint"));
  const webNotice = preview.web_mode === "disabled"
    ? "邀请试用不联网查找条款。"
    : "联网查询可能发送公开链接、服务名、地区和购买渠道。缺少关键条款时，内置搜索可补查一轮。";
  body.append(node("p", "以下是本轮材料和会携带的历史摘要。" + webNotice + "计算输入有误时，模型可根据已有材料修正一次。", "hint"));
  const materials = node("div", "", "preview-materials");
  for (const part of preview.content) {
    if (part.type === "input_text") {
      materials.append(node("pre", part.text, "preview-text"));
    } else if (part.type === "input_image") {
      const image = node("img");
      image.alt = "实际将发送的处理后截图";
      image.src = blobURL(part.image_url);
      urls.push(image.src);
      materials.append(image);
    } else if (part.type === "input_file") {
      const link = node("a", "打开待发送文件：" + part.filename);
      link.href = blobURL(part.file_data);
      link.target = "_blank";
      link.rel = "noopener";
      urls.push(link.href);
      materials.append(link, node("p", "此文件将整体发送，请先在外部工具完成脱敏。", "hint"));
    }
  }
  body.append(materials);
  const check = node("input");
  check.type = "checkbox";
  const label = node("label", "", "review-consent");
  label.append(check, "我已检查材料、历史摘要和接收方，同意将上述内容发送用于分析。");
  const back = button("返回修改");
  const send = button("确认发送并分析");
  send.className = "primary";
  send.disabled = true;
  check.addEventListener("change", () => { send.disabled = !check.checked; });
  const actions = node("div", "", "dialog-actions");
  actions.append(back, send);
  dialog.append(label, actions, node("p", "删除会话不能撤回已发送给模型服务商的材料。", "hint"));
  document.body.append(dialog);
  return new Promise(resolve => {
    let accepted = false;
    const abort = () => dialog.close();
    back.addEventListener("click", () => dialog.close());
    send.addEventListener("click", () => { accepted = true; dialog.close(); });
    dialog.addEventListener("close", () => {
      signal?.removeEventListener("abort", abort);
      urls.forEach(url => URL.revokeObjectURL(url));
      dialog.remove();
      resolve(accepted);
    }, { once: true });
    signal?.addEventListener("abort", abort, { once: true });
    dialog.showModal();
  });
}

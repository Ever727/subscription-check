import { el, action, decision, MiB, attachmentPayload, validateFiles } from "./ui.js";
import { editImage } from "./privacy.js";

async function pageBitmap(pdf, index, longEdge) {
  const page = await pdf.getPage(index);
  try {
    const base = page.getViewport({ scale: 1 });
    const scale = Math.min(3, longEdge / Math.max(base.width,base.height));
    const viewport = page.getViewport({scale});
    const canvas = el("canvas");
    canvas.width = Math.ceil(viewport.width);
    canvas.height = Math.ceil(viewport.height);
    if (!canvas.width || !canvas.height) throw Error("页面尺寸无效。");
    await page.render({canvas,viewport}).promise;
    return canvas;
  } finally {
    page.cleanup();
  }
}

export function pageNumbers(value, max, limit) {
  const set = new Set();
  for (const token of value.split(/[，,]/)) {
    const m = /^(\d+)(?:\s*-\s*(\d+))?$/.exec(token.trim());
    const start = Number(m?.[1]), end = Number(m?.[2] || start);
    if (!m || start < 1 || end > max || start > end) throw Error("请填写有效页码，例如 1, 3-4。");
    for (let n=start; n<=end; n++) {
      set.add(n);
      if (set.size > limit) throw Error("本轮还可添加 " + limit + " 页。");
    }
  }
  return [...set];
}

async function selectPages(pdf, limit, signal) {
  const dialog = el("dialog","","pages");
  dialog.setAttribute("aria-label","本机选择 PDF 页面");
  const view = el("div");
  const pager = el("div","","pager"), page = el("input");
  page.type = "number"; page.min = 1; page.max = pdf.numPages; page.value = 1;
  page.setAttribute("aria-label","当前预览页码");
  const label = el("label","要处理的页码"), pages = el("input");
  pages.value = "1"; pages.placeholder = "例如 1, 3-4"; label.append(pages);
  let selected = [], edited = false, current = 1;
  pages.oninput = () => { edited = true; };
  const error = el("p","","notice"); error.hidden = true;
  const prev = action("上一页",()=>renderPage(current-1));
  const next = action("下一页",()=>renderPage(current+1));
  const ok = action("逐页遮盖",()=>{
    try {
      selected = pageNumbers(pages.value,pdf.numPages,limit);
      dialog.close("select");
    } catch(e) { error.textContent = e.message; error.hidden = false; }
  },"solid");
  async function renderPage(number) {
    current = Math.max(1,Math.min(pdf.numPages,Math.trunc(number) || 1));
    page.value = current;
    if (!edited) pages.value = current;
    prev.disabled = next.disabled = page.disabled = ok.disabled = true;
    view.textContent = "正在本机渲染…";
    try {
      const canvas = await pageBitmap(pdf,current,820);
      view.replaceChildren(canvas);
      ok.disabled = false;
    } catch { view.textContent = "无法渲染这一页，请选择其他页面。"; }
    page.disabled = false;
    prev.disabled = current === 1;
    next.disabled = current === pdf.numPages;
  }
  page.onchange = ()=>renderPage(Number(page.value));
  pager.append(prev,page,"/ " + pdf.numPages,next);
  const actions = el("div","","actions");
  actions.append(action("取消",()=>dialog.close()),ok);
  dialog.append(el("h2","选择 PDF 页面"),
    el("p","仅选中页会转为图片。逐页确认遮盖后加入材料，原文件保留在浏览器中。","note"),
    view,pager,label,el("small","本轮还可选 " + limit + " 页，可用逗号或短横线指定多页。"),error,actions);
  document.body.append(dialog);
  renderPage(1);
  const choice = await decision(dialog,signal);
  dialog.remove();
  return choice === "select" ? selected : [];
}

async function editPdf(file, limit, signal) {
  const base = "/vendor/pdfjs/";
  let library;
  try { library = await import("/vendor/pdfjs/legacy/build/pdf.mjs"); }
  catch { throw Error("本机 PDF 组件未加载。请先安装项目依赖，或将所需页面截成图片。"); }
  library.GlobalWorkerOptions.workerSrc = base + "legacy/build/pdf.worker.mjs";
  const task = library.getDocument({data: new Uint8Array(await file.arrayBuffer()),
    isEvalSupported:false, cMapUrl:base+"cmaps/", cMapPacked:true,
    standardFontDataUrl:base+"standard_fonts/", wasmUrl:base+"wasm/"});
  const result = [];
  try {
    const pdf = await task.promise;
    const pages = await selectPages(pdf,limit,signal);
    for (const page of pages) {
      if (signal.aborted) break;
      const canvas = await pageBitmap(pdf,page,2300);
      const png = await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
      if (!png) throw Error("无法生成所选页的图片。");
      const processed = await editImage(png,signal,page);
      if (processed) result.push({file:processed,page});
    }
    return result;
  } catch (e) {
    if (e.name === "PasswordException") throw Error("请先在本机解锁 PDF，或改用截图。");
    throw Error("PDF 处理失败，请检查文件或改用截图。");
  } finally { await task.destroy(); }
}

export async function processFiles(files, previous, signal) {
  const drafts = previous.slice();
  for (const file of files) {
    signal.throwIfAborted();
    if (drafts.length >= 5) throw Error("每轮最多添加 5 份材料。");
    if (/\.pdf$/i.test(file.name)) {
      drafts.push(...await editPdf(file,5-drafts.length,signal));
    } else if (/^image\/(png|jpeg|webp)$/.test(file.type)) {
      const processed = await editImage(file,signal);
      if (processed) drafts.push({file:processed});
    } else if (/\.(txt|md|docx)$/i.test(file.name)) {
      if (file.size > 8*MiB) throw Error("文件超过 8 MiB，请截取相关内容。");
      const name = /\.docx$/i.test(file.name) ? "attachment.docx" : "attachment.txt";
      drafts.push({file:new File([file],name,{type:file.type})});
    } else throw Error("支持 PNG、JPG、WebP、PDF、TXT、Markdown 和 DOCX。");
    validateFiles(drafts);
  }
  return drafts;
}

export async function encode(item) {
  const reader = new FileReader();
  return new Promise((resolve,reject)=>{
    reader.onload = () => resolve(attachmentPayload(item,reader.result));
    reader.onerror = () => reject(Error("读取材料失败，请重新添加。"));
    reader.readAsDataURL(item.file);
  });
}

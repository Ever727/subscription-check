import { $, action, decision, el, group, icon, setupDialog } from "./ui.js";
import { MODES, showMaterial } from "./privacy.js";

export function detail(title, ...parts) {
  const d = $("detail");
  setupDialog(d,title);
  d.append(...parts);
  const controls = el("div","","actions");
  controls.append(action("关闭",()=>d.close(),"solid"));
  d.append(controls);
  return decision(d);
}

function openCitation(ref, turn, turns) {
  const target = ref.historical ? turn.number - turn.history_size + ref.turn - 1 : turn.number;
  const source = turns[target-1];
  const rows = [el("p",(ref.historical ? "历史材料" : "本轮材料") + " · 第 " + target + " 轮","note")];
  if (ref.page) rows.push(el("p","PDF 第 " + ref.page + " 页"));
  if (ref.url) rows.push(el("p",ref.url,"copy"));
  if (ref.original_url && ref.original_url !== ref.url) rows.push(el("p","原地址 " + ref.original_url,"note"));
  if (ref.retrieved_at) rows.push(el("small","取得于 " + ref.retrieved_at));
  if (ref.truncated) rows.push(el("small","只读取了部分页面。"));
  if (ref.region) rows.push(el("p","识别区域 · " + ref.region));
  rows.push(el("blockquote",ref.quote));
  if (ref.context && ref.context !== ref.quote) rows.push(el("h3","相邻原文"),el("p",ref.context,"copy"));
  if (ref.kind === "image") {
    const item = source?.materials.find(x => x.kind === "image" && ref.label.startsWith(x.label));
    if (item) rows.push(showMaterial(item));
    rows.push(el("small","请对照处理后的图片核对文字。有出入时，可在输入区选择「更正识别」。"));
  }
  if (turn.demo) rows.push(el("small","演练使用模拟资料。"));
  return detail(ref.label,...rows);
}

function calculation(c) {
  const displayUnit = c.display_unit || (c.currency_verified === false ? "元" : c.currency);
  const d = group("查看计算 · " + c.value + " " + displayUnit);
  d.append(el("p",c.expression + " = " + c.value,"copy"));
  for (const [name,item] of Object.entries(c.inputs)) {
    const unit = {money:displayUnit,count:"个",months:"个月"}[item.unit] || "";
    d.append(el("p",name + " = " + item.value + " " + unit));
  }
  for (const assumption of c.assumptions) d.append(el("small","假设 · " + assumption));
  return d;
}

export function renderTurns(turns) {
  const fragment = document.createDocumentFragment();
  for (const turn of turns) {
    const article = el("article"), result = turn.result;
    const question = el("div",turn.message,"question");
    if (turn.mode !== "normal") question.append(el("small",MODES[turn.mode]));
    if (turn.materials.length) question.append(action("查看材料 · " + turn.materials.length,
      ()=>detail("第 " + turn.number + " 轮材料",...turn.materials.map(showMaterial)),"cite"));
    const heading = el("div","","answer-title"), logo = el("img");
    logo.src = "/mark.svg"; logo.alt = "";
    heading.append(logo, "订阅有数", el("span",turn.demo ? "本机演练 · 模拟数据" :
      result.status === "legacy" ? "旧版记录 · 只读" : turn.model,"badge"));
    article.append(question,heading);
    for (const claim of result.claims) {
      const p = el("div","","answer");
      if (claim.verdict === "CONDITIONAL") p.append(el("span","有条件","badge")," ");
      p.append(claim.text);
      const refs = el("div");
      for (const [i,ref] of claim.evidence.entries()) {
        const b = action("依据 " + (i+1) + " · " + ref.label,()=>openCitation(ref,turn,turns),"cite");
        b.prepend(icon("book"));
        refs.append(b);
      }
      p.append(refs);
      if (claim.calculation) p.append(calculation(claim.calculation));
      article.append(p);
    }
    if (result.status === "legacy") article.append(el("div",result.answer,"answer"));
    for (const gap of result.gaps) article.append(el("p",gap,"gap"));
    if (result.state?.sources?.length) {
      const sources = group("已读取的公开资料 · " + result.state.sources.length);
      for (const s of result.state.sources) sources.append(action(s.label,()=>detail("读取的公开原文",showMaterial(s)),"cite"));
      article.append(sources);
    }
    const usage = result.usage;
    if (usage) {
      const summary = [(turn.demo ? "模拟请求 " : "模型请求 ") + usage.calls + " 次",
        usage.usage_missing ? "用量未完整返回" : usage.total_tokens + " tokens",
        "外部网页请求 " + (usage.web?.http ?? 0) + " 次", usage.elapsed_seconds + " 秒"];
      article.append(el("span",summary.join(" · "),"meta"));
    }
    fragment.append(article);
  }
  $("turns").replaceChildren(fragment);
}

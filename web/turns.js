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

function citations(claim, turn, turns) {
  const refs = el("div");
  for (const [i,ref] of claim.evidence.entries()) {
    const b = action("依据 " + (i+1) + " · " + ref.label,()=>openCitation(ref,turn,turns),"cite");
    b.prepend(icon("book"));
    refs.append(b);
  }
  return refs;
}

function displayUnit(c) {
  return c.display_unit || (c.currency_verified === false ? "元" : c.currency);
}

function appendFormula(target,c) {
  target.append(el("p",c.expression + " = " + c.value,"copy"));
  for (const [name,item] of Object.entries(c.inputs)) {
    const unit = {money:displayUnit(c),count:"个",months:"个月",years:"年",periods:"期"}[item.unit] || "";
    target.append(el("p",name + " = " + item.value + " " + unit));
  }
  for (const assumption of c.assumptions) target.append(el("small","假设 · " + assumption));
}

// Reconstruct tables from this turn's published rows only. Even a saved total
// needs its complete set of approved line IDs; never add up the visible rows.
export function billingPlans(claims) {
  const plans = new Map();
  for (const claim of claims) {
    const b = claim.calculation?.billing;
    if (!b || b.version !== 1 || !b.plan_id || !b.line_id ||
        !["SUPPORTED","CONDITIONAL"].includes(claim.verdict)) continue;
    if (!plans.has(b.plan_id)) plans.set(b.plan_id,[]);
    plans.get(b.plan_id).push(claim);
  }
  for (const [plan,rows] of plans) {
    const lines = rows.filter(c=>c.calculation.billing.role === "line");
    const byId = new Map(lines.map(c=>[c.calculation.billing.line_id,c]));
    const summaries = rows.filter(c=>["subtotal","total"].includes(c.calculation.billing.role));
    const deps = summaries[0]?.calculation.billing.depends_on;
    const complete = byId.size > 0 && byId.size === lines.length && summaries.length === 1 &&
      Array.isArray(deps) && deps.length === byId.size && new Set(deps).size === byId.size &&
      deps.every(id=>byId.has(id)) && !byId.has(summaries[0].calculation.billing.line_id) &&
      (lines.every(c=>c.verdict === "SUPPORTED") ||
        (summaries[0].verdict === "CONDITIONAL" && summaries[0].calculation.billing.condition));
    if (complete) byId.set(summaries[0].calculation.billing.line_id,summaries[0]);
    if (lines.length) plans.set(plan,Array.from(byId.values()));
    else plans.delete(plan);
  }
  return plans;
}

function billingTable(rows, turn, turns, prefix) {
  const table = el("table","","billing");
  table.append(el("caption","费用明细"));
  const header = table.createTHead().insertRow();
  for (const title of ["费用项目","单价","计费数量","金额"]) {
    const th = el("th",title);
    th.scope = "col";
    header.append(th);
  }
  for (const [i,claim] of rows.entries()) {
    const c = claim.calculation, b = c.billing;
    const body = table.createTBody(), row = body.insertRow();
    const name = el("th",b.label);
    name.scope = "row";
    if (b.period && b.period !== b.label) name.append(el("small",b.period));
    row.append(name);
    if (b.role === "line") row.append(el("td",b.unit_price),el("td",b.quantity));
    else {
      name.colSpan = 3;
      body.className = "billing-sum";
    }
    const amount = row.insertCell();
    amount.className = "billing-amount";
    amount.append(el("strong",c.value + " " + displayUnit(c)));
    if (claim.verdict === "CONDITIONAL" || b.condition) {
      const condition = body.insertRow().insertCell();
      condition.className = "billing-condition";
      condition.colSpan = 4;
      if (claim.verdict === "CONDITIONAL") condition.append(el("span","有条件","badge")," ");
      condition.append(b.condition || claim.text);
    }
    const info = body.insertRow();
    info.hidden = true;
    info.id = prefix+"-"+i;
    const toggle = action("计算与依据",()=>{
      info.hidden = !info.hidden;
      toggle.setAttribute("aria-expanded",String(!info.hidden));
    },"billing-toggle");
    toggle.setAttribute("aria-controls",info.id);
    toggle.setAttribute("aria-expanded","false");
    toggle.setAttribute("aria-label",[b.label,b.period].filter(Boolean).join(" ")+"的计算与依据");
    toggle.append(icon("down"));
    amount.append(toggle);
    const details = info.insertCell();
    details.colSpan = 4;
    details.className = "billing-details";
    details.append(el("p",claim.text));
    if (b.derivation) details.append(el("p",b.derivation));
    appendFormula(details,c);
    details.append(citations(claim,turn,turns));
  }
  return table;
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
    const plans = billingPlans(result.claims);
    for (const claim of result.claims) {
      if (claim.calculation?.billing !== undefined) {
        const id = claim.calculation.billing?.plan_id;
        if (plans.has(id)) {
          article.append(billingTable(plans.get(id), turn, turns, "bill-"+turn.number+"-"+plans.size));
          plans.delete(id);
        }
        continue;
      }
      const p = el("div","","answer");
      if (claim.verdict === "CONDITIONAL") p.append(el("span","有条件","badge")," ");
      p.append(claim.text,citations(claim,turn,turns));
      if (claim.calculation) {
        const c = claim.calculation;
        const d = group("查看计算 · " + c.value + " " + displayUnit(c));
        appendFormula(d,c);
        p.append(d);
      }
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

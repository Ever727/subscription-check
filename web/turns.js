import { $, action, decision, el, group, icon, setupDialog, turnSources } from "./ui.js";
import { MODES, showMaterial } from "./privacy.js";

export const TASK_VERSIONS = new Map([
  ["v2.5", "V2.5"], ["v2.5-r2", "V2.5 R2"], ["v2.5-r3", "V2.5 R3"]
]);

export function detail(title, ...parts) {
  const d = $("detail");
  setupDialog(d,title);
  d.append(...parts);
  const controls = el("div","","actions");
  controls.append(action("关闭",()=>d.close(),"solid"));
  d.append(controls);
  return decision(d);
}

// Resolve the saved identity, never a position in a non-contiguous history selection.
export function locateCitation(ref, turn, turns) {
  if (!ref.source_id || !Number.isInteger(ref.turn_id) || ref.turn_id > turn.number || ref.version == null) return;
  const source = turns.find(t=>t.number === ref.turn_id);
  if (!source || (turn.task_id && turn.task_id !== source.task_id)) return;
  const hits = turnSources(source).filter(item=>item.source_id === ref.source_id && item.version === ref.version &&
    item.kind === ref.kind && item.content && (!ref.page || ref.page === item.page));
  if (hits.length !== 1) return;
  const item = hits[0];
  if (ref.kind === "image") return {item};
  const chars = Array.from(item.content);
  const pos = ref.offset;
  if (!Number.isInteger(pos) || pos < 0 || !ref.quote) return;
  const end = pos + Array.from(ref.quote).length;
  if (chars.slice(pos,end).join("") !== ref.quote) return;
  // Context must come from this turn's authorized view, which masks stale facts.
  // Expanding a quote against the raw attachment could revive an obsolete neighbour.
  if (!Number.isInteger(ref.context_offset)) return {item,before:"",after:""};
  const context = Array.from(ref.context || "");
  const at = pos - ref.context_offset, stop = end - ref.context_offset;
  if (at < 0 || context.slice(at,stop).join("") !== ref.quote) return;
  return {item,before:context.slice(0,at).join(""),after:context.slice(stop).join("")};
}

function openCitation(ref, turn, turns) {
  const stable = TASK_VERSIONS.has(turn.result.contract_version) || !!ref.source_id;
  const match = stable && locateCitation(ref,turn,turns);
  if (stable && !match) return detail("无法定位原件",el("p","原件、版本或片段不匹配，请回到原轮次核对材料。"));
  const target = stable ? ref.turn_id :
    ref.historical ? turn.number - turn.history_size + ref.turn - 1 : turn.number;
  const rows = [el("p",(target !== turn.number ? "历史材料" : "本轮材料") + " · 第 " + target + " 轮","note")];
  if (ref.page) rows.push(el("p","PDF 第 " + ref.page + " 页"));
  if (ref.url) rows.push(el("p",ref.url,"copy"));
  if (ref.original_url && ref.original_url !== ref.url) rows.push(el("p","原地址 " + ref.original_url,"note"));
  if (ref.retrieved_at) rows.push(el("small","取得于 " + ref.retrieved_at));
  if (ref.truncated) rows.push(el("small","只读取了部分页面。"));
  if (ref.region) rows.push(el("p","识别区域 · " + ref.region));
  if (match && ref.kind === "correction") rows.push(el("p","用户更正依据 · " + match.item.basis));
  rows.push(el("blockquote",ref.quote));
  if (match && ref.kind !== "image") {
    const context = el("p","","copy");
    context.append(match.before, el("mark",ref.quote), match.after);
    rows.push(el("h3","原文第 " + (ref.offset + 1) + " 字起"),context);
  } else if (ref.context && ref.context !== ref.quote) rows.push(el("h3","相邻原文"),el("p",ref.context,"copy"));
  if (ref.kind === "image") {
    const item = match ? match.item :
      turns[target-1]?.materials.find(x => x.kind === "image" && ref.label.startsWith(x.label));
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

const states = {answered:"已核对",conditional:"有条件",partial:"部分核对",open:"待核对",
  waiting:"待补充",conflict:"依据冲突",unverified:"核验未完成"};

function questionSections(article, questions) {
  const sections = new Map();
  for (const q of questions || []) {
    const section = el("section","","topic");
    // Use the user's own request. An unreviewed model-supplied intent might
    // otherwise smuggle a conclusion into the heading after a failed review.
    const heading = el("h3",q.anchors?.map(a=>a.quote).join(" · ") || "待核对的问题");
    const state = Object.hasOwn(states,q.state) ? q.state : "unverified";
    heading.append(el("span",states[state],"badge " + state));
    section.append(heading);
    article.append(section);
    sections.set(q.id,section);
  }
  return sections;
}

function repairNotice(result) {
  if (!TASK_VERSIONS.has(result.contract_version) || result.execution !== "stopped") return;
  switch (result.repair?.outcome) {
    case "recheck_transport_error":
      return result.diagnostics?.includes("provider_timeout") ? "复审超时" : "复审请求中断";
    case "repair_transport_error": return "修订请求中断";
    case "budget_stop": return result.usage?.usage_missing ? "未收到完整用量，已停止修订" : "本轮修订达到资源限制";
    case "repair_invalid": return "修订内容未通过检查";
    case "recheck_invalid":
    case "recheck_rejected": return "修订内容未通过复审";
  }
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
    const sections = questionSections(article,result.questions);
    const plans = billingPlans(result.claims);
    for (const claim of result.claims) {
      const container = sections.get(claim.targets?.[0]) || article;
      if (claim.calculation?.billing !== undefined) {
        const id = claim.calculation.billing?.plan_id;
        if (plans.has(id)) {
          container.append(billingTable(plans.get(id), turn, turns, "bill-"+turn.number+"-"+plans.size));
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
      container.append(p);
    }
    if (result.status === "legacy") article.append(el("div",result.answer,"answer"));
    for (const [i,gap] of result.gaps.entries()) {
      const container = sections.get(result.gap_items?.[i]?.targets?.[0]) || article;
      container.append(el("p",gap,"gap"));
    }
    const notice = repairNotice(result);
    if (notice) article.append(el("p",notice + "，仅展示已核对的部分。","gap"));
    else if (result.review_status === "invalid" || result.review_status === "incomplete")
      article.append(el("p","本轮有内容尚未完成核验，仅展示已核对的部分。","gap"));
    if (result.state?.sources?.length) {
      const sources = group("已读取的公开资料 · " + result.state.sources.length);
      for (const s of result.state.sources) sources.append(action(s.label,()=>detail("读取的公开原文",showMaterial(s)),"cite"));
      article.append(sources);
    }
    const usage = result.usage;
    if (usage) {
      const summary = [(turn.demo || turn.model === "本机脚本模型" ? "模拟请求 " : "模型请求 ") + usage.calls + " 次",
        usage.usage_missing ? "用量未完整返回" : usage.total_tokens + " tokens",
        "外部网页请求 " + (usage.web?.http ?? 0) + " 次", usage.elapsed_seconds + " 秒"];
      article.append(el("span",summary.join(" · "),"meta"));
    }
    fragment.append(article);
  }
  $("turns").replaceChildren(fragment);
}

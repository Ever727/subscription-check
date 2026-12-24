import { $, action, decision, el, setupDialog } from "./ui.js";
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

// The local history decoder provides a read-only transcript for older sessions.
export function renderLegacy(turns) {
  const fragment = document.createDocumentFragment();
  for (const turn of turns) {
    const article = el("article"), result = turn.result;
    const question = el("div",turn.message,"question");
    if (turn.mode !== "normal") question.append(el("small",MODES[turn.mode]));
    if (turn.materials.length) question.append(action("查看材料 · " + turn.materials.length,
      ()=>detail("第 " + turn.number + " 轮材料",...turn.materials.map(showMaterial)),"cite"));
    const heading = el("div","","answer-title"), logo = el("img");
    logo.src = "/mark.svg"; logo.alt = "";
    heading.append(logo, "订阅有数", el("span","旧版记录 · 只读","badge"));
    if (turn.demo) heading.append(el("span","本机演练","badge"));
    article.append(question,heading,el("div",result.answer,"answer"));
    fragment.append(article);
  }
  $("turns").replaceChildren(fragment);
}

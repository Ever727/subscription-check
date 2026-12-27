import test from "node:test";
import assert from "node:assert/strict";
import { draftBody, EMPTY_SCOPE } from "../web/ui.js";
import { answerSections, currentTurns, locateV3, locations } from "../web/v3.js";

test("V3 仅按审查通过的独立标题分段，正文、空行及原始顺序不变",()=>{
  const review={decision:"approve",fold_details:true};
  assert.deepEqual(answerSections({review,answer:"结论〔E1〕\r\n\r\n  ## 操作步骤  \r\n- 取消"}),[
    {lines:["结论〔E1〕",""]},{title:"操作步骤",lines:["- 取消"]},
  ]);
  assert.deepEqual(answerSections({review:{...review,scope:"full"},answer:"No refund\n## Steps\nCancel\n## Policy details\nExceptions"}),[
    {lines:["No refund"]},{title:"Steps",lines:["Cancel"]},{title:"Policy details",lines:["Exceptions"]},
  ]);
});

test("V3 旧答复、未授权折叠、缺正文、意外标题或分段不明确时保留全文",()=>{
  const approved={decision:"approve",fold_details:true};
  const answer="结论\n## 条款细节\n例外";
  const full=answer=>[{lines:answer.split("\n")}];
  for (const review of [undefined,{decision:"approve"},{...approved,fold_details:"true"},
    {...approved,decision:"revise"},{...approved,scope:"excerpt"}])
    assert.deepEqual(answerSections({answer,review}),full(answer));
  for (const text of ["## 条款细节\n例外","短答","结论提到 ## 条款细节","问题\n## 操作步骤\n \n## 条款细节\n例外",
    answer+"\n## 操作步骤\n ",answer+"\n## 条款细节\n其他",answer+"\n## Steps\n取消",
    answer+"\n### 重要提示\n限时",answer+"\n## 操作步骤 附注\n取消"])
    assert.deepEqual(answerSections({answer:text,review:approved}),full(text));
});

const doc={id:"E1",kind:"text",label:"条款",content:"💡首月27元，续费27元",version:1,turn:1};
const edit={id:"C1",action:"correct",source_id:"E1",old:"27",new:"29",offset:3,task_id:"a",turn:1,active:true};
const first={task_id:"a",number:1,sources:[doc]};
const session={
  id:"session",contract_version:"v3",revision:5,active_task:"a",
  tasks:{a:{id:"a",revision:1,demo:false,recipient:"local",scope:{region:"香港"}}},
  turns:[first,{task_id:"b",number:2,sources:[doc]}],events:[edit],
};

test("V3 更正按 Unicode 码点定位，隐藏已更正区域并排除重叠",()=>{
  assert.deepEqual(locations(doc,"27",[]).map(p=>p.offset),[3,9]);
  const found=locations(doc,"27",[edit]);
  assert.deepEqual(found.map(p=>p.offset),[9]);
  assert.match(found[0].label,/首月██元/);
  assert.deepEqual(locations(doc,"月2",[edit]),[]);
  assert.deepEqual(locations({...doc,kind:"image"},"27",[]),[]);
});

test("V3 引用按任务、轮次、版本和字符范围查找，不跳到相同编号的其他原件",()=>{
  const ref={label:"E1.1",turn:1,source_id:"E1",source_version:1,start:3,end:6};
  assert.equal(locateV3(ref,first,session).content,"27元");
  for (const change of [{turn:2},{source_version:2},{kind:"image"},{start:-1},{end:100}])
    assert.equal(locateV3({...ref,...change},first,session),undefined);
  assert.equal(locateV3(ref,session.turns[1],session),undefined);
  assert.equal(locateV3({label:"C1",turn:1},first,session).content,"29");
});

test("V3 历史建议排除其他任务、地区、接收方及演练材料",()=>{
  assert.deepEqual(currentTurns(session,false,EMPTY_SCOPE,"local"),[first]);
  assert.deepEqual(currentTurns(session,false,{region:"台湾"},"local"),[]);
  assert.deepEqual(currentTurns(session,false,EMPTY_SCOPE,"other"),[]);
  assert.deepEqual(currentTurns(session,true,EMPTY_SCOPE,"local"),[]);
});

test("V3 未授权来源轮次时，即使有已勾选的更正也不附带",()=>{
  const form=new FormData();
  form.set("message","请核对");
  form.set("mode","normal");
  form.append("selected_correction","C1");
  form.append("selected_correction","C2");
  const body=()=>draftBody(session,form,EMPTY_SCOPE,false);
  assert.deepEqual(body().correction_selection,[]);
  form.append("selected_turn","1");
  assert.deepEqual(body().correction_selection,["C1"]);
  assert.equal(body().task_revision,1);
  form.set("mode","switch");
  assert.deepEqual(body().correction_selection,[]);
  assert.deepEqual(body().history_selection,[]);
  form.set("mode","correction");
  assert.throws(body,/记忆面板/);
});

test("V3 操作后必须选中一轮并确认是同一订阅，历史会话只读",()=>{
  const form=new FormData();
  form.set("message","请核对");
  form.set("mode","after");
  const body=()=>draftBody(session,form,EMPTY_SCOPE,false);
  assert.throws(body,/勾选/);
  form.set("selected_turn","1");
  assert.throws(body,/确认/);
  form.set("same","on");
  assert.equal(body().same_subscription,true);
  assert.equal(body().later_observation,false);
  form.set("later","on");
  assert.equal(body().later_observation,true);
  assert.throws(()=>draftBody({...session,legacy:true},form,EMPTY_SCOPE,false),/查阅/);
});

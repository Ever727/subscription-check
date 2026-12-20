import test from "node:test";
import assert from "node:assert/strict";
import { scopeFrom, withoutWeb, draftBody, attachmentPayload, MiB, validateFiles } from "../web/ui.js";
import { pageNumbers } from "../web/documents.js";

const session = {id:"a",revision:3};
const data = obj => new Map(Object.entries({mode:"normal",message:"请核对",...obj}));
const scope = { web:true,service:"音乐",region:"香港",channel:"官网",plan:"",topics:["取消"],domains:["example.org"] };

test("公开范围逐项授权，收窄不保留主题和网站",()=>{
  const form = data({...scope,topics:"取消，取消",domains:"example.org"});
  assert.deepEqual(scopeFrom(form,false),scope);
  assert.deepEqual(scopeFrom(form,true),withoutWeb(scope));
  assert.throws(()=>scopeFrom(data({web:true}),false));
  assert.throws(()=>scopeFrom(data({...scope,topics:"1,2,3,4,5,6,7,8,9"}),false));
});

test("历史默认关闭，切换任务始终隔离",()=>{
  const run = obj => draftBody(session,data(obj),scope,false);
  assert.equal(run({}).include_history,false);
  assert.equal(run({history:true}).include_history,true);
  assert.equal(run({history:true,mode:"switch"}).include_history,false);
  assert.equal(run({}).revision,3);
});
test("更正有旧值、新值和依据，普通提问不继承更正字段",()=>{
  const change = {old:"9",new:"19",basis:"第 2 页"};
  const run = obj => draftBody(session,data({...change,mode:"correction",...obj}),scope,false);
  assert.deepEqual(run({}).correction,change);
  assert.throws(()=>run({basis:" "}));
  assert.equal(run({mode:"normal"}).correction,undefined);
});
test("操作后须确认同一订阅",()=>{
  assert.throws(()=>draftBody(session,data({mode:"after"}),scope,false));
  assert.equal(draftBody(session,data({mode:"after",same:true}),scope,false).same_subscription,true);
});
test("PDF 页码保序去重，拒绝越界及超额范围",()=>{
  assert.deepEqual(pageNumbers("3, 1-2，3",3,3),[3,1,2]);
  for (const s of ["0","2-1","1-4","4","1,b",""]) assert.throws(()=>pageNumbers(s,3,3));
  assert.throws(()=>pageNumbers("1-1000000",1000000,5));
});
test("PNG 只带通用文件名、内容与页码",()=>{
  assert.deepEqual(attachmentPayload({file:{name:"attachment.png"},page:2},"data:image/png;base64,eA=="),
    {name:"attachment.png",page:2,data:"eA=="});
  assert.throws(()=>attachmentPayload({file:{name:"original.pdf"}},"x"));
});
test("材料限制按处理后的大小和份数判断",()=>{
  const item = n => ({file:{size:n*MiB}});
  assert.doesNotThrow(()=>validateFiles([item(8),item(8),item(4)]));
  assert.throws(()=>validateFiles([item(9)]));
  assert.throws(()=>validateFiles([item(8),item(8),item(5)]));
  assert.throws(()=>validateFiles(Array(6).fill(item(1))));
});

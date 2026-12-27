import test from "node:test";
import assert from "node:assert/strict";
import { scopeFrom, withoutWeb, attachmentPayload, MiB, validateFiles } from "../web/ui.js";
import { pageNumbers } from "../web/documents.js";
const data = obj => new Map(Object.entries({mode:"normal",message:"请核对",...obj}));
const scope = { web:true,service:"音乐",region:"香港",channel:"官网",plan:"",topics:["取消"],domains:["example.org"] };

test("公开范围逐项授权，收窄不保留主题和网站",()=>{
  const form = data({...scope,topics:"取消，取消",domains:"example.org"});
  assert.deepEqual(scopeFrom(form,false),scope);
  assert.deepEqual(scopeFrom(form,true),withoutWeb(scope));
  assert.throws(()=>scopeFrom(data({web:true}),false));
  assert.throws(()=>scopeFrom(data({...scope,topics:"1,2,3,4,5,6,7,8,9"}),false));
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

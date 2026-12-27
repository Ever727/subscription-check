import assert from "node:assert/strict";
import { test } from "node:test";
import { modelRequest, validateFiles, validatePreview } from "../web/public.js";
import { MiB } from "../web/ui.js";

test("公开版个人模型只传白名单字段，不继承托管配置",()=>{
  const form=new FormData();
  const expected={mode:"personal",model:"my-model",protocol:"chat",base_url:"https://model.example/v1",
    api_key:"synthetic",images:false};
  for (const [field,value] of Object.entries({...expected,mode:"hosted",key_env:"ignored",model:" my-model "}))
    if (field!=="images") form.set(field,value);
  assert.deepEqual(modelRequest(form),expected);
  form.set("images","on");
  assert.deepEqual(modelRequest(form),{...expected,images:true});
});

test("公开版多标签切换模型或重新输入密钥后，旧标签不会向变更的接收方发起分析",()=>{
  const config={cloud_model:{mode:"personal"},custom_id:"a",recipient:"https://model.example/v1",model:"m"};
  const p={cloud_mode:"personal",profile_id:"a",recipient:config.recipient,model:"m"};
  assert.doesNotThrow(()=>validatePreview(config,p));
  for (const change of [{cloud_mode:"hosted"},{profile_id:"b"},{model:"other"},{recipient:"different"}])
    assert.throws(()=>validatePreview(config,{...p,...change}),/重新预览/);
});

test("公开版最多上传 5 份材料，图片和 PDF 渲染页计入合计 8 MiB 上限",()=>{
  const upload=size=>({file:{size}});
  assert.doesNotThrow(()=>validateFiles([upload(7*MiB),upload(MiB)]));
  assert.throws(()=>validateFiles([upload(8*MiB),upload(1)]),/8 MiB/);
  assert.throws(()=>validateFiles(Array.from({length:6},()=>upload(1))),/5 份/);
});

// Only the public server loads this module. No visitor credentials in browser storage.
import { $, el, icon, action, MiB } from "./ui.js";
import { detail } from "./turns.js";

const dialogs = `
<dialog id="cloud-model" aria-labelledby="cloud-model-title">
  <h2 id="cloud-model-title">选择模型</h2>
  <div id="cloud-options"></div>
  <p class="note">同一浏览器的标签页共用配置。切换模型后，之前的材料不会自动带入新模型。</p>
  <form id="cloud-form" autocomplete="off">
    <h3>使用自己的 API Key</h3>
    <label>服务地址<select name="base_url" required></select></label>
    <div class="pair">
      <label>接口协议<select name="protocol">
        <option value="chat">Chat Completions</option>
        <option value="responses">Responses API</option>
      </select></label>
      <label>模型 ID<input name="model" maxlength="180" required autocomplete="off" spellcheck="false"></label>
    </div>
    <label>API Key<input type="password" name="api_key" maxlength="2048" autocomplete="off" required spellcheck="false" placeholder="输入所选服务的个人密钥"></label>
    <label class="tick"><input type="checkbox" name="images">模型支持图片及 PDF 选页</label>
    <p class="note">测试或启用时，密钥会提交到试用服务器，在内存中临时使用，由服务器代你向所选服务发起请求。测试会发送固定示例，后续分析需单独确认，费用均由你的账户承担。</p>
    <div class="actions">
      <button id="cloud-test" type="button">测试连接</button>
      <button id="cloud-save" class="solid" type="submit">启用个人模型</button>
    </div>
  </form>
  <p role="status" id="cloud-status" hidden></p>
  <div class="actions">
    <button id="cloud-forget">清除个人密钥</button>
    <div class="spacer"></div>
    <button data-close>关闭</button>
  </div>
</dialog>
<dialog id="cloud-feedback" aria-labelledby="cloud-feedback-title">
  <h2 id="cloud-feedback-title"></h2>
  <form autocomplete="off">
    <p class="note">自愿提交。匿名反馈仅包含你的选择和意见，不附带对话、附件或密钥。反馈保留 30 天，清除试用记录不会删除已提交的反馈。</p>
    <label>从哪里了解到订阅有数？（选填）<select name="source">
      <option value="unknown">不填写</option>
      <option value="friend">他人推荐</option>
      <option value="invite">项目组邀请</option>
      <option value="search">自行发现</option>
      <option value="other">其他</option>
    </select></label>
    <label>哪些地方有帮助或需要改进？（选填）
      <textarea name="comment" rows="3" maxlength="300" placeholder="最多 300 字，请勿填写个人信息、账号或密钥"></textarea>
    </label>
    <p role="alert" class="notice" hidden></p>
    <div class="actions">
      <button type="button" data-close>取消</button>
      <button id="cloud-submit" type="submit" class="solid">确认提交反馈</button>
    </div>
  </form>
</dialog>`;

export function modelRequest(data) {
  return {
    mode:"personal", protocol:data.get("protocol"), base_url:data.get("base_url"),
    model:data.get("model").trim(), api_key:data.get("api_key").trim(), images:data.has("images"),
  };
}

export function validateFiles(drafts) {
  if (drafts.length > 5 || drafts.reduce((sum,item)=>sum+item.file.size,0) > 8*MiB)
    throw Error("每轮最多 5 份材料，合计不超过 8 MiB。PDF 每个选中页计一份。");
}

export function validatePreview(config, p) {
  if (config.cloud_model.mode !== p.cloud_mode || config.custom_id !== p.profile_id ||
      config.recipient !== p.recipient || config.model !== p.model)
    throw Error("此浏览器中的模型配置已变化。请刷新页面，确认模型后重新预览。");
}

function modelDialog(config, api, changed) {
  const dialog=$("cloud-model"), form=$("cloud-form"), field=form.elements;
  const status=$("cloud-status");
  let pending=false;
  function message(text="",error=false) {
    status.hidden=!text;
    status.textContent=text;
    status.className=error ? "notice" : "note";
  }
  async function submit(data, test=false) {
    if (pending) return;
    pending=true;
    const buttons=dialog.querySelectorAll("button, input, select");
    for (const node of buttons) node.disabled=true;
    message(test ? "正在连接…" : "正在更新模型…");
    try {
      const result=await api(test?"cloud/test":"cloud/model",data);
      if (test) message(result.message || "连接成功。");
      else {
        field.api_key.value="";
        Object.assign(config,result);
        dialog.close();
        changed();
      }
    } catch (error) { message(error.message,true); }
    finally {
      pending=false;
      for (const node of buttons) node.disabled=false;
    }
  }
  function personal(test) {
    if (!form.reportValidity()) return;
    const data=modelRequest(new FormData(form));
    if (!data.model || !data.api_key) return message("请填写模型 ID 和密钥。",true);
    submit(data,test);
  }
  form.onsubmit=e=>{e.preventDefault(); personal(false);};
  form.oninput=()=>message();
  $("cloud-test").onclick=()=>personal(true);
  $("cloud-forget").onclick=()=>submit({mode:"forget"});
  dialog.oncancel=e=>{if (pending) e.preventDefault();};
  dialog.onclose=()=>{form.reset(); message();};
  return ()=>{
    form.reset();
    const {mode,personal,hosted,endpoints}=config.cloud_model;
    const box=$("cloud-options");
    box.replaceChildren();
    for (const [key,label,model] of [["hosted","团队提供",hosted],["personal","个人付费",personal]]) {
      if (!model) continue;
      const button=action("",()=>{if (key!==mode) submit({mode:key});});
      button.id="cloud-"+key;
      button.setAttribute("aria-pressed",String(key===mode));
      const title=el("span",label+" · "+model.model);
      title.append(el("small",model.base_url+" · "+(model.images?"可用图片":"仅文字")));
      button.append(title,el("span",key===mode?"当前使用":"切换","badge"));
      box.append(button);
    }
    if (!hosted) box.prepend(el("p","团队模型暂未开放。请配置个人模型后开始使用。","note"));
    $("cloud-forget").hidden=!personal;
    form.hidden=!endpoints.length;
    field.base_url.replaceChildren(...endpoints.map(url=>new Option(url,url)));
    const initial=personal || hosted;
    if (initial && endpoints.includes(initial.base_url)) {
      field.base_url.value=initial.base_url;
      field.protocol.value=initial.protocol;
      field.model.value=initial.model;
      field.images.checked=initial.images;
    }
    field.base_url.onchange=()=>{
      field.api_key.value=field.model.value="";
      field.images.checked=false;
      field.protocol.value="chat";
    };
    $("cloud-save").textContent=personal?"替换并启用个人模型":"启用个人模型";
    dialog.showModal();
  };
}

function feedbackControls(api) {
  const dialog=$("cloud-feedback"), form=dialog.querySelector("form");
  const sent=new Set(), error=form.querySelector(".notice");
  dialog.oncancel=e=>{if ($("cloud-submit").disabled) e.preventDefault();};
  dialog.onclose=()=>{form.reset(); form.onsubmit=null; error.hidden=true;};
  return (id,turn,approved)=>{
    const key=id+"/"+turn;
    const row=el("div","","feedback");
    const thank=()=>row.replaceChildren(el("span","感谢反馈"));
    function ask(solved) {
      $("cloud-feedback-title").textContent="第 "+turn+" 轮反馈 · "+(solved?"已解决":"未解决");
      form.onsubmit=async event=>{
        event.preventDefault();
        if ($("cloud-submit").disabled) return;
        const {source,comment}=form.elements;
        for (const input of form.elements) input.disabled=true;
        try {
          await api("cloud/feedback",{id,turn,solved,source:source.value,comment:comment.value.trim()});
          sent.add(key);
          thank();
          dialog.close();
        } catch (e) { error.textContent=e.message; error.hidden=false; }
        finally { for (const input of form.elements) input.disabled=false; }
      };
      dialog.showModal();
    }
    if (sent.has(key)) thank();
    else {
      row.append("这次回答解决了问题吗？");
      if (approved) row.append(action("已解决",()=>ask(true),"small-button"));
      row.append(action("未解决",()=>ask(false),"small-button"));
    }
    return row;
  };
}

// Only activity timestamps and end signals cross tabs. Never poll
// to keep a visitor alive, and don't create a fresh session in an inactive tab.
function trialLifetime(reset) {
  const duration=2*60*60*1000;
  const channel=typeof BroadcastChannel==="function" ? new BroadcastChannel("subscription-trial") : null;
  let ended=false, timer, deadline=0;
  function end(reason) {
    if (ended) return;
    ended=true;
    clearTimeout(timer);
    channel?.close();
    reset();
    for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
    for (const form of document.forms) form.reset();
    for (const id of ["sessions","detail","preview","v3-dialog","confirm","cloud-options","scope-summary","task-picker"])
      $(id).replaceChildren();
    for (const node of document.body.children) node.hidden=true;
    const panel=el("main","","invite-main");
    panel.id="cloud-ended";
    panel.append(el("h1","订阅有数"),el("p",reason),action("重新开始",()=>location.reload(),"solid"));
    document.body.append(panel);
  }
  function check() {
    if (ended) return;
    clearTimeout(timer);
    const remaining=deadline-Date.now();
    if (remaining<=0) end("本次试用已过期。");
    else timer=setTimeout(check,remaining);
  }
  function renew(at) {
    if (ended || at+duration<=deadline) return;
    deadline=at+duration;
    check();
  }
  if (channel) channel.onmessage=({data})=>{
    if (data==="clear") end("本次试用已在其他标签页清除。");
    else if (data==="expired") end("本次试用已过期。");
    else if (Number.isFinite(data)) renew(Math.min(data,Date.now()));
  };
  document.addEventListener("visibilitychange",check);
  window.addEventListener("pageshow",e=>{ if (e.persisted) end("重新打开试用以查看当前记录。"); });
  renew(Date.now());
  return {
    get ended() { return ended; },
    response(path,status) {
      if (status===401) {
        channel?.postMessage("expired");
        return end("本次试用已过期。");
      }
      if (status!==200) return;
      if (path==="cloud/clear") {
        channel?.postMessage("clear");
        end("本次试用已清除。");
        return;
      }
      const at=Date.now();
      renew(at);
      channel?.postMessage(at);
    }
  };
}

export function initPublic(config,api,closeMenu,confirm,report,reset,changed) {
  document.body.classList.add("public-trial");
  document.title="在线试用 · 订阅有数";
  document.body.insertAdjacentHTML("beforeend",dialogs);
  const lifetime=trialLifetime(reset);
  for (const button of document.querySelectorAll("#cloud-model [data-close],#cloud-feedback [data-close]"))
    button.onclick=()=>button.closest("dialog").close();
  const open=modelDialog(config,api,changed);
  const quota=el("span");
  quota.id="cloud-quota";
  quota.setAttribute("role","status");
  $("engine").after(quota);
  $("engine").onclick=$("settings").onclick=()=>{closeMenu(); open();};
  $("attach").title="最多 5 份，合计 8 MiB。PDF 选页计为图片。";
  $("storage").onclick=$("privacy").onclick=()=>{
    closeMenu();
    detail("试用隐私与存储",
      el("p","预览时材料先上传到试用服务器，确认发送后交给所选模型。请先去除姓名、订单号和账号等个人信息。每轮最多 5 份材料，合计 8 MiB。PDF 按选中页计。"),
      el("p","对话、附件和个人模型密钥临时保留在试用服务器内存，同一浏览器可访问。空闲 2 小时或服务重启后清除。共用设备上请主动清除本次试用。"),
      el("p","为执行使用限额，浏览器会保留 24 小时的额度标识，服务器只保留当天的匿名网络计数。每日匿名使用统计保留 30 天，不附带聊天内容或密钥。"),
      el("p","分析启动后消耗一次额度，即使中止也会计入。删除记录不能撤回已发给服务商的材料。自愿提交的匿名反馈另行保留 30 天。"));
  };
  const clear=action("清除本次试用",async()=>{
    closeMenu();
    if (!await confirm("清除本次试用？","该浏览器的对话、材料和个人密钥将被清除。今日额度不会重置，匿名使用统计和反馈仍保留 30 天。","清除",true)) return;
    clear.disabled=true;
    try { await api("cloud/clear",{}); location.reload(); }
    catch(e) { clear.disabled=false; report(e); }
  });
  clear.id="cloud-clear";
  clear.prepend(icon("trash"));
  $("privacy").after(clear);

  let unavailable=true;
  const left=()=>config.quota[config.cloud_model.mode+"_left"];
  function checkSend() {
    if (lifetime.ended || !config.has_key || !left()) $("send").disabled=true;
  }
  function controls(disabled) {
    unavailable=disabled;
    checkSend();
    const hosted=config.cloud_model.mode==="hosted";
    const label=config.has_key ? (hosted?"团队提供":"个人付费") : "配置模型";
    $("engine").replaceChildren(icon("globe"),label,icon("down"));
    $("engine").title=config.has_key ? "切换模型 · "+config.model : label;
    $("storage").replaceChildren(icon("clock"),"临时保存");
    $("storage").title="试用服务器内存 · 空闲 2 小时清除";
    clear.disabled=disabled;
    quota.textContent=config.has_key?"今日剩余 "+left()+" 轮":"";
    $("helper").textContent="预览时材料会上传到试用服务器，确认后交给模型。空闲 2 小时清除。";
    if (!config.has_key || !left()) {
      const setup=action("选择模型",open,"small-button");
      setup.disabled=disabled;
      $("helper").replaceChildren(config.has_key?"当前模型今日额度已用完。":"请先配置个人模型。",setup);
    }
  }
  function response(path,status,value) {
    lifetime.response(path,status);
    if (value?.quota) config.quota=value.quota;
    if (status===429 && path!=="config") api("config").then(()=>controls(unavailable)).catch(()=>{});
  }
  return {get ended() { return lifetime.ended; },controls,checkSend,response,feedback:feedbackControls(api),validateFiles,
    validatePreview:p=>validatePreview(config,p)};
}

import { $, action, el } from "./ui.js";
import { detail } from "./turns.js";

let trial;

export function initGuest(config, api, report, controls) {
  const quota = el("span");
  quota.id = "trial-quota";
  quota.setAttribute("role", "status");
  quota.title = "指定模型 · " + config.model;
  $("engine").before(quota);
  trial = { config, api, controls, quota };
  document.title = "邀请试用 · 订阅有数";
  $("subtitle").textContent = "仅用演示文字或 TXT、MD 文件试用，请勿提交真实账单和个人信息。";
  $("upload").accept = config.file_types.join(",");
  $("upload").multiple = false;
  $("message").maxLength = config.max_message_chars;
  $("attach").title = "添加一份 TXT 或 MD 文件，最大 16 KiB";
  $("storage").onclick = $("privacy").onclick = () => detail("试用隐私与存储",
    el("p", config.storage_notice),
    el("p", "材料先提交到试用服务器生成预览。确认后，选中的内容才会发送给 " + config.model + "。本入口不使用网页工具。"),
    el("p", "点击确认并成功启动任务后计一次试用，即使中途停止或分析失败也会计入。退出不会删除历史或重置额度。"));
  const logout = action("退出试用", async () => {
    logout.disabled = true;
    try {
      await api("logout", {});
      location.replace("/");
    } catch (error) {
      logout.disabled = false;
      report(error);
    }
  });
  logout.id = "trial-logout";
  $("privacy").after(logout);
  window.addEventListener("focus", refreshQuota);
  guestControls(config);
}

function refreshQuota() {
  trial.api("config").catch(() => {}); // A later request will surface connection errors.
}

export function guestResponse(path, status, value) {
  if (status === 401 && (trial || path === "config")) {
    location.replace("/");
    return;
  }
  if (!trial) return;
  if (status === 429 && path !== "config") refreshQuota();
  if (Number.isInteger(value?.remaining_turns) && value.remaining_turns < trial.config.remaining_turns) {
    trial.config.remaining_turns = value.remaining_turns;
    trial.controls();
  }
}

export function guestControls(config) {
  if (!config?.trial || !trial) return;
  for (const id of ["engine", "settings", "storage", "save", "scope", "new-private"]) $(id).hidden = true;
  $("storage").title = "自动保存至试用服务器内存";
  const left = config.remaining_turns;
  trial.quota.textContent = left ? "邀请试用 · 剩余 " + left + " 轮" : "试用次数已用完";
  $("helper").textContent = left ? "预览时材料会上传到试用服务器。会话仅保留在服务器内存中，重启即清除。" :
    "仍可查看和删除历史会话。";
  if (!left) {
    $("examples").hidden = true;
    $("send").disabled = $("attach").disabled = $("message").readOnly = true;
  }
}

export function guestFiles(config, chosen, drafts) {
  if (!config?.trial) return;
  if (chosen.length + drafts.length > config.max_files) throw Error("每次可添加一个 TXT 或 MD 文件。");
  for (const file of chosen) {
    if (!config.file_types.some(ext => file.name.toLowerCase().endsWith(ext)) || file.type.startsWith("image/")) {
      throw Error("邀请试用仅支持 TXT 和 MD 文件。");
    }
    if (file.size > config.max_file_bytes) throw Error("请将文件缩小至 16 KiB 以内。");
  }
}

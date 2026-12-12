const inviteForm = document.querySelector("#invite-form");
const inviteCode = document.querySelector("#invite-code");
const inviteSubmit = document.querySelector("#invite-submit");
const inviteError = document.querySelector("#invite-error");
const showCode = document.querySelector("#show-code");

function revealCode(visible) {
  inviteCode.type = visible ? "text" : "password";
  showCode.textContent = visible ? "隐藏" : "显示";
  showCode.setAttribute("aria-pressed", String(visible));
}

function showInviteError(text) {
  inviteError.textContent = text;
  inviteError.hidden = !text;
  inviteCode.setAttribute("aria-invalid", String(Boolean(text)));
}

showCode.addEventListener("click", () => revealCode(inviteCode.type === "password"));
inviteCode.addEventListener("input", () => showInviteError(""));
inviteForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (inviteSubmit.disabled) return;
  const code = inviteCode.value.trim();
  if (!code) {
    showInviteError("请输入邀请码。");
    inviteCode.focus();
    return;
  }
  showInviteError("");
  revealCode(false);
  inviteCode.readOnly = true;
  showCode.disabled = inviteSubmit.disabled = true;
  inviteSubmit.textContent = "正在验证…";
  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    if (response.ok) {
      inviteCode.value = "";
      // A previous trial session might have expired while a job was active.
      try { sessionStorage.removeItem("subscription-active-jobs"); } catch { /* Storage is optional. */ }
      location.replace("/");
      return;
    }
    const result = await response.json();
    showInviteError(result.error || "邀请码验证失败，请重新输入。");
  } catch {
    showInviteError("暂时无法连接试用服务，请稍后重试。");
  }
  inviteCode.readOnly = false;
  showCode.disabled = inviteSubmit.disabled = false;
  inviteSubmit.textContent = "进入试用";
  inviteCode.focus();
  inviteCode.select();
});

const DEFAULTS = {
  label: "", protocol: "responses", base_url: "https://api.openai.com/v1", auth: "key", key_env: "",
  model: "", max_tokens: 6000, temperature: "", reasoning: "", json_mode: "auto",
  token_parameter: "max_tokens", images: true, pdf: true, web: true,
};
const SELECTION_KEY = "subscription-check.selected-model";

function element(tag, text = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function option(value, text) {
  const node = element("option", text);
  node.value = value;
  return node;
}

function storedSelection() {
  try {
    return localStorage.getItem(SELECTION_KEY) || "";
  } catch {
    return "";
  }
}

export function setupModels(post, onChange) {
  const dialog = document.querySelector("#model-settings");
  const form = document.querySelector("#model-form");
  const picker = document.querySelector("#chat-model");
  const sidebar = document.querySelector("#saved-models");
  const status = document.querySelector("#model-status");
  const webPicker = document.querySelector("#web-model");
  const webStatus = document.querySelector("#web-model-status");
  const fieldset = document.querySelector("#model-fields");
  const addButton = document.querySelector("#add-model");
  const testButton = document.querySelector("#test-model");
  const saveButton = document.querySelector("#save-model");
  const removeButton = document.querySelector("#remove-model");
  const modelList = document.querySelector("#remote-models");
  const field = (name) => form.elements.namedItem(name);
  let profiles = [];
  let selectedId = storedSelection();
  let webId = "";
  let editing;
  let busy = false;
  let trial = false;

  const selected = () => profiles.find((profile) => profile.id === selectedId);

  function message(text, tone = "") {
    status.textContent = text;
    status.className = "model-status" + (tone ? " " + tone : "");
    status.hidden = !text;
  }

  function rememberSelection() {
    try {
      localStorage.setItem(SELECTION_KEY, selectedId);
    } catch {
      // The selection is still available for this tab.
    }
  }

  function renderProfiles() {
    sidebar.replaceChildren(...profiles.map((profile) => {
      const row = element("button", profile.label);
      row.type = "button";
      row.className = "profile-row";
      row.setAttribute("aria-pressed", String(editing?.id === profile.id));
      row.disabled = busy;
      let subtitle = profile.model;
      if (profile.read_only) subtitle = "环境变量";
      else if (!profile.ready) subtitle = "待填写密钥";
      row.append(element("small", subtitle));
      row.addEventListener("click", () => fill(profile));
      return row;
    }));
  }

  function syncPicker() {
    const optionNodes = profiles.map((profile) => option(profile.id, profile.label + (profile.ready ? "" : " · 待认证")));
    if (!selectedId) optionNodes.unshift(option("", "选择模型"));
    optionNodes.push(option("manage", "模型配置…"));
    picker.replaceChildren(...optionNodes);
    picker.value = selectedId;
    picker.title = selected()?.base_url || "选择要使用的模型";
    rememberSelection();
  }

  function update(next, prefer = selectedId) {
    trial = next.trial === true;
    profiles = next.models || [];
    picker.hidden = trial;
    document.querySelector("#open-model-settings").hidden = trial;
    if (trial) {
      // The host chooses the model. Do not overwrite a local model preference
      // or offer any settings, key entry or provider discovery in this mode.
      selectedId = next.default_model_id || profiles[0]?.id || "";
      const fixed = selected();
      picker.replaceChildren(...(fixed ? [option(fixed.id, fixed.label)] : []));
      picker.disabled = true;
      if (dialog.open) dialog.close();
      dialog.hidden = true;
      onChange();
      return;
    }
    selectedId = profiles.some((profile) => profile.id === prefer) ? prefer : (next.default_model_id || profiles[0]?.id || "");
    webId = next.web_model_id || "";
    syncPicker();
    renderProfiles();
    const webProfiles = profiles.filter((profile) => profile.web);
    webPicker.replaceChildren(option("", "内置网页搜索"), ...webProfiles.map((profile) => option(profile.id, profile.label)));
    webPicker.value = webProfiles.some((profile) => profile.id === webId) ? webId : "";
    onChange();
  }

  function showFields() {
    const auth = field("auth").value;
    const native = field("protocol").value === "responses";
    document.querySelector("#key-field").hidden = auth !== "key";
    document.querySelector("#key-env-field").hidden = auth !== "env";
    document.querySelector("#key-hint").hidden = auth !== "key";
    document.querySelector("#token-field").hidden = native;
    document.querySelector("#web-flag").hidden = !native;
  }

  function lockControls(locked) {
    busy = locked;
    fieldset.disabled = locked || Boolean(editing?.read_only);
    addButton.disabled = locked;
    testButton.disabled = locked;
    saveButton.disabled = locked || Boolean(editing?.read_only);
    removeButton.disabled = locked;
    webPicker.disabled = locked;
    renderProfiles();
  }

  function fill(profile) {
    editing = profile;
    document.querySelector("#model-form-title").textContent = profile?.label || "添加模型";
    document.querySelector(".model-advanced").open = false;
    for (const [name, value] of Object.entries(DEFAULTS)) {
      const input = field(name);
      const current = profile?.[name] ?? value;
      if (input.type === "checkbox") input.checked = current;
      else input.value = current;
    }
    field("api_key").value = "";
    field("api_key").placeholder = profile?.has_key ? "留空沿用当前密钥" : "输入该接口的密钥";
    modelList.replaceChildren();
    saveButton.hidden = Boolean(profile?.read_only);
    removeButton.hidden = !profile || profile.read_only;
    showFields();
    message("");
    lockControls(busy);
  }

  function open() {
    if (trial) return;
    if (!dialog.open) {
      if (!busy) fill(selected());
      dialog.showModal();
    }
  }

  function payload() {
    if (editing?.read_only) return { id: editing.id };
    const values = { id: editing?.id || "" };
    for (const name of Object.keys(DEFAULTS)) {
      const input = field(name);
      if (input.type === "checkbox") values[name] = input.checked;
      else if (input.type === "number") values[name] = input.value === "" ? null : input.valueAsNumber;
      else values[name] = input.value.trim();
    }
    if (values.auth === "key") values.api_key = field("api_key").value;
    return values;
  }

  async function perform(waitText, action) {
    if (trial || busy) return;
    lockControls(true);
    message(waitText);
    try {
      await action();
    } catch (error) {
      message(error.message, "error");
    } finally {
      lockControls(false);
    }
  }

  picker.addEventListener("change", () => {
    if (trial) return;
    if (picker.value === "manage") {
      picker.value = selectedId;
      open();
      return;
    }
    selectedId = picker.value;
    syncPicker();
    onChange();
  });
  document.querySelector("#open-model-settings").addEventListener("click", open);
  document.querySelector("#close-model-settings").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { field("api_key").value = ""; });
  addButton.addEventListener("click", () => {
    fill();
    field("label").focus();
  });
  form.addEventListener("input", () => { if (!busy) message(""); });
  field("auth").addEventListener("change", showFields);
  field("base_url").addEventListener("input", () => {
    modelList.replaceChildren();
    const requiresNewKey = editing?.has_key && field("base_url").value.trim() !== editing.base_url;
    field("api_key").placeholder = requiresNewKey ? "地址更改后请填写该接口的密钥" : (editing?.has_key ? "留空沿用当前密钥" : "输入该接口的密钥");
  });
  field("protocol").addEventListener("change", () => {
    const native = field("protocol").value === "responses";
    for (const name of ["images", "pdf", "web"]) field(name).checked = native;
    modelList.replaceChildren();
    showFields();
  });
  document.querySelector("#discover-models").addEventListener("click", () => {
    if (!field("base_url").reportValidity()) return;
    const values = payload();
    perform("正在读取接口模型…", async () => {
      const response = await post("/api/models/discover", values);
      modelList.replaceChildren(...response.models.map((model) => option(model, model)));
      if (!field("model").value && response.models.length === 1) field("model").value = response.models[0];
      message(response.models.length ? "已读取 " + response.models.length + " 个模型。可在模型 ID 中输入并选择。" : "接口未返回模型，可手动填写模型 ID。", "good");
    });
  });
  testButton.addEventListener("click", () => {
    if (!form.reportValidity()) return;
    const values = payload();
    perform("正在测试模型…", async () => {
      const response = await post("/api/models/test", values);
      message("测试通过 · " + response.checks.join("、") + " · " + response.elapsed_ms + " ms", "good");
    });
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (editing?.read_only) return;
    const values = payload();
    perform("正在保存…", async () => {
      const response = await post("/api/models/save", values);
      update(response, response.selected_id);
      dialog.close();
    });
  });
  removeButton.addEventListener("click", () => {
    if (!editing || !window.confirm("删除「" + editing.label + "」的配置？")) return;
    const id = editing.id;
    perform("正在删除…", async () => {
      update(await post("/api/models/remove", { id }));
      fill(selected());
    });
  });
  webPicker.addEventListener("change", () => {
    if (trial || busy) return;
    const id = webPicker.value;
    lockControls(true);
    webStatus.hidden = false;
    webStatus.textContent = "保存中…";
    post("/api/models/web", { id }).then((response) => {
      update(response);
      webStatus.textContent = "已保存";
    }).catch((error) => {
      webPicker.value = webId;
      webStatus.textContent = error.message;
    }).finally(() => { lockControls(false); });
  });

  return {
    open, selected, update,
    disable(value) {
      picker.disabled = trial || value;
    },
  };
}

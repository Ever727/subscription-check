const TEMPLATE = `<dialog id="model-settings" aria-labelledby="model-settings-title">
    <div class="settings-head">
      <h2 id="model-settings-title">模型配置</h2>
      <button id="close-model-settings" class="secondary" type="button">关闭</button>
    </div>
    <div class="settings-layout">
      <div class="settings-sidebar">
        <button id="add-model" class="secondary" type="button">添加模型</button>
        <div id="saved-models" class="saved-models" aria-label="已保存的模型"></div>
      </div>
      <form id="model-form" class="model-form" autocomplete="off">
        <h3 id="model-form-title">添加模型</h3>
        <fieldset id="model-fields" class="model-fields">
          <div class="model-grid">
            <label>显示名称<input name="label" type="text" maxlength="70" placeholder="留空时使用模型 ID"></label>
            <label>接口协议
              <select name="protocol">
                <option value="responses">Responses API</option>
                <option value="chat">Chat Completions（兼容接口）</option>
              </select>
            </label>
            <label class="wide-field">API 地址
              <input name="base_url" type="text" maxlength="1600" list="api-addresses" required spellcheck="false" placeholder="https://api.openai.com/v1">
            </label>
            <datalist id="api-addresses">
              <option value="https://api.openai.com/v1"></option>
              <option value="http://127.0.0.1:11434/v1"></option>
              <option value="http://127.0.0.1:1234/v1"></option>
            </datalist>
            <label>认证方式
              <select name="auth">
                <option value="key">API Key</option>
                <option value="env">环境变量</option>
                <option value="none">无需认证</option>
              </select>
            </label>
            <label id="key-field">API Key
              <input name="api_key" type="password" maxlength="2048" autocomplete="new-password" placeholder="输入该接口的密钥">
            </label>
            <label id="key-env-field" hidden>环境变量名
              <input name="key_env" type="text" maxlength="70" placeholder="SUBSCRIPTION_MODEL_MY_KEY" spellcheck="false">
            </label>
            <p id="key-hint" class="hint wide-field field-hint">输入的密钥保存在本次服务运行期间。长期使用可选环境变量。</p>
            <div class="model-id-row wide-field">
              <label>模型 ID
                <input name="model" type="text" maxlength="180" list="remote-models" required spellcheck="false" placeholder="填写或读取接口列表">
              </label>
              <button id="discover-models" class="secondary" type="button">读取模型</button>
              <datalist id="remote-models"></datalist>
            </div>
          </div>
          <details class="model-advanced">
            <summary>生成参数与能力</summary>
            <div class="model-grid">
              <label>最大输出 token<input name="max_tokens" type="number" min="128" max="32000" step="1" required></label>
              <label>温度<input name="temperature" type="number" min="0" max="2" step="any" placeholder="使用接口默认值"></label>
              <label>推理强度
                <select name="reasoning">
                  <option value="">使用接口默认值</option><option value="none">关闭</option><option value="low">低</option>
                  <option value="medium">中</option><option value="high">高</option><option value="xhigh">很高</option>
                </select>
              </label>
              <label id="review-effort" hidden>复核推理
                <select name="review_reasoning">
                  <option value="auto">自动</option><option value="follow">跟随主答</option>
                </select>
                <small>自动模式仅在并行科技 DeepSeek V4 低推理配置下关闭复核的深度思考。</small>
              </label>
              <label>JSON 输出
                <select name="json_mode">
                  <option value="auto">按协议自动选择</option><option value="schema">JSON Schema</option>
                  <option value="object">JSON 对象</option><option value="prompt">由提示词约定</option>
                </select>
              </label>
              <label id="token-field" hidden>输出长度参数
                <select name="token_parameter"><option>max_tokens</option><option>max_completion_tokens</option></select>
              </label>
              <div class="model-flags wide-field">
                <label><input name="images" type="checkbox">图片输入（含 PDF 选页）</label>
              </div>
            </div>
          </details>
        </fieldset>
        <p class="note">模型需支持函数调用并返回用量。连接测试只发送固定示例，可能产生费用。切换模型后仅沿用同一配置、模型和地址下的历史。</p>
        <div class="model-actions">
          <button id="test-model" class="secondary" type="button">测试连接</button>
          <button id="save-model" class="solid" type="submit">保存并选择</button>
          <button id="remove-model" class="quiet remove-model" type="button" hidden>删除</button>
        </div>
        <p id="model-status" class="model-status" role="status" hidden></p>
      </form>
    </div>
  </dialog>`;

const DEFAULTS = {
  label: "", protocol: "responses", base_url: "https://api.openai.com/v1", auth: "key", key_env: "",
  model: "", max_tokens: 6000, temperature: "", reasoning: "", json_mode: "auto",
  token_parameter: "max_tokens", images: true, review_reasoning: "auto",
};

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

export function setupModels(config, post, onChange) {
  if (config.demo_only || config.trial) return;
  if (config.model_error) {
    const warning = element("p", config.model_error + " 修复后请重启本机服务。仍可使用内置模型。");
    warning.className = "notice";
    document.querySelector("#setup .actions").before(warning);
  }
  if (!config.models_enabled) return;
  document.body.insertAdjacentHTML("beforeend", TEMPLATE);
  const picker = element("select");
  picker.id = "chat-model";
  picker.setAttribute("aria-label", "选择分析模型");
  document.querySelector(".toolbar .mode").after(picker);
  const manageButton = element("button", "管理自定义模型");
  manageButton.type = "button";
  manageButton.id = "open-model-settings";
  document.querySelector("#setup .actions").prepend(manageButton);
  const dialog = document.querySelector("#model-settings");
  const form = document.querySelector("#model-form");
  const sidebar = document.querySelector("#saved-models");
  const status = document.querySelector("#model-status");
  const fieldset = document.querySelector("#model-fields");
  const addButton = document.querySelector("#add-model");
  const testButton = document.querySelector("#test-model");
  const saveButton = document.querySelector("#save-model");
  const removeButton = document.querySelector("#remove-model");
  const modelList = document.querySelector("#remote-models");
  const field = (name) => form.elements.namedItem(name);
  let profiles = config.models;
  let selectedId = config.custom_id;
  let editing;
  let busy = false;

  const selected = () => profiles.find((profile) => profile.id === selectedId);

  function message(text, tone = "") {
    status.textContent = text;
    status.className = "model-status" + (tone ? " " + tone : "");
    status.hidden = !text;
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
    const builtin = config.builtin_label + " · " + config.builtin_model;
    picker.replaceChildren(option("", builtin),
        ...profiles.map(p => option(p.id, p.label + (p.ready ? "" : " · 待认证"))),
        option("manage", "管理自定义模型…"));
    picker.value = selectedId;
    // The composer resets after sending or opening a session.
    picker.selectedOptions[0].defaultSelected = true;
    picker.title = selected()?.base_url || builtin;
  }

  function update(next) {
    config = next;
    profiles = next.models;
    selectedId = next.custom_id;
    syncPicker();
    onChange(next);
  }

  function showFields() {
    const auth = field("auth").value;
    const native = field("protocol").value === "responses";
    document.querySelector("#key-field").hidden = auth !== "key";
    document.querySelector("#key-env-field").hidden = auth !== "env";
    document.querySelector("#key-hint").hidden = auth !== "key";
    document.querySelector("#token-field").hidden = native;
    document.querySelector("#review-effort").hidden = native;
  }

  function lockControls(locked) {
    busy = locked;
    fieldset.disabled = locked || Boolean(editing?.read_only);
    addButton.disabled = locked;
    testButton.disabled = locked;
    saveButton.disabled = locked;
    removeButton.disabled = locked;
    picker.disabled = manageButton.disabled = locked;
    document.querySelector("#close-model-settings").disabled = locked;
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
    saveButton.textContent = profile?.read_only ? "使用此模型" : "保存并选择";
    removeButton.hidden = !profile || profile.read_only;
    showFields();
    message("");
    lockControls(busy);
  }

  function open() {
    if (!dialog.open) {
      fill(selected());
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
    if (busy) return;
    lockControls(true);
    message(waitText);
    try {
      await action();
    } catch (error) {
      if (dialog.open) message(error.message, "error");
      else {
        picker.value = selectedId;
        const alert = document.querySelector("#error");
        alert.textContent = error.message;
        alert.hidden = false;
      }
    } finally {
      lockControls(false);
    }
  }

  picker.addEventListener("change", () => {
    if (picker.value === "manage") {
      picker.value = selectedId;
      open();
      return;
    }
    const id = picker.value;
    perform("正在切换…", async () => {
      update(await post("models/select", {id}));
      if (!config.has_key) {
        if (selected()) open();
        else document.querySelector("#engine").click();
      }
    });
  });
  manageButton.addEventListener("click", () => {
    document.querySelector("#settings-box").close();
    open();
  });
  dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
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
    field("api_key").value = "";
    field("key_env").value = "";
    const requiresNewKey = editing?.has_key && field("base_url").value.trim() !== editing.base_url;
    field("api_key").placeholder = requiresNewKey ? "地址更改后请填写该接口的密钥" : (editing?.has_key ? "留空沿用当前密钥" : "输入该接口的密钥");
  });
  field("protocol").addEventListener("change", () => {
    const native = field("protocol").value === "responses";
    field("images").checked = native;
    modelList.replaceChildren();
    showFields();
  });
  document.querySelector("#discover-models").addEventListener("click", () => {
    if (!field("base_url").reportValidity()) return;
    const values = payload();
    perform("正在读取接口模型…", async () => {
      const response = await post("models/discover", values);
      modelList.replaceChildren(...response.models.map((model) => option(model, model)));
      if (!field("model").value && response.models.length === 1) field("model").value = response.models[0];
      message(response.models.length ? "已读取 " + response.models.length + " 个模型。可在模型 ID 中输入并选择。" : "接口未返回模型，可手动填写模型 ID。", "good");
    });
  });
  testButton.addEventListener("click", () => {
    if (!form.reportValidity()) return;
    const values = payload();
    perform("正在测试模型…", async () => {
      const response = await post("models/test", values);
      message("测试通过 · " + response.checks.join("、") + " · " + response.elapsed_ms + " ms", "good");
    });
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = payload();
    perform("正在保存…", async () => {
      update(await post(editing?.read_only ? "models/select" : "models/save", values));
      dialog.close();
    });
  });
  removeButton.addEventListener("click", () => {
    if (!editing || !window.confirm("删除「" + editing.label + "」的配置？")) return;
    const id = editing.id;
    perform("正在删除…", async () => {
      update(await post("models/remove", { id }));
      fill(selected());
    });
  });
  syncPicker();
}

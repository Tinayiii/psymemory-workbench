/* Native model setup and consent panels inside the DSH workbench. */
(() => {
  'use strict';

  const providerPresets = new Map([
    ['siliconflow', { label: '硅基流动', baseUrl: 'https://api.siliconflow.cn/v1', model: 'deepseek-ai/DeepSeek-V4.1-Flash' }],
    ['deepseek', { label: 'DeepSeek 官方', baseUrl: 'https://api.deepseek.com', model: 'deepseek-flash' }],
    ['dashscope', { label: '阿里云百炼（北京）', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'deepseek-v4.1-flash' }],
    ['zhipu', { label: '智谱开放平台', baseUrl: 'https://open.bigmodel.cn/api/paas/v4' }],
    ['openai', { label: 'OpenAI', baseUrl: 'https://api.openai.com/v1' }],
  ]);
  const customProvider = '__custom__';
  const thinkingFields = ['enable_thinking', 'extraction_enable_thinking', 'pattern_semantic_enable_thinking'];

  const modelPrompt = `我想把日记和对话整理到 PsyMemory。请帮我查一份可以直接填进「设置 → 模型配置」的配置。

请帮我查询当前DSH desktop中配置的模型信息。或本地配置的模型key，如果我已经在用某家模型服务，列出我所使用的服务商和请求地址，让我选择或确认。

先给我能提取第一条记忆的配置，只需要「服务商」「API 地址」「原文提取模型」三项。提取优先用 DeepSeek V4.1 Flash，请根据服务商配置指南核对实际使用的模型 ID。

接着单独列出以后做长期模式时可以补填的「高级设置」。通用模型可以沿用原文提取模型。模式提取优先核对 GLM-5.3。向量模型用来找出说法不同、意思相近的经历。推荐使用 Qwen/Qwen3-Embedding-4B 模型并选择 1024 维编码，并告诉我是否可以沿用上方的 API 地址和密钥。

如果推荐模型用不了，请告诉我你的推荐方案。`;

  const modelMarkup = `
    <div class="dsh-model-tabs" role="tablist" aria-label="模型配置方式">
      <button type="button" role="tab" id="dsh-tab-own" aria-controls="dsh-model-form">自己配置 API</button>
      <button type="button" role="tab" id="dsh-tab-host" aria-controls="dsh-model-host">使用 DSH 模型</button>
      <button type="button" role="tab" id="dsh-tab-ai" aria-controls="dsh-model-ai">让AI帮助配置</button>
    </div>
    <form id="dsh-model-form" role="tabpanel" aria-labelledby="dsh-tab-own">
      <p class="dsh-setup-description">选择一家服务商，填入 API 密钥。先用一个模型就能开始。</p>
      <div class="dsh-model-scroll"><fieldset data-model-fields>
        <label>服务商<span class="dsh-provider-select"><select name="provider" required></select></span></label>
        <label class="dsh-custom-provider" data-custom-provider hidden>服务商名称<input name="provider_name" required autocomplete="off"></label>
        <div class="dsh-model-columns">
          <label>API 地址<input name="base_url" type="url" required autocomplete="off"></label>
          <label>原文提取模型<input name="extraction_model" required autocomplete="off"></label>
        </div>
        <label>API 密钥<input name="api_key" type="password" autocomplete="new-password" aria-describedby="dsh-key-status"></label>
        <p id="dsh-key-status" class="dsh-setup-hint"></p>
        <details class="workbench-disclosure dsh-model-advanced" data-model-advanced>
          <summary><span>高级设置</span><span class="dsh-advanced-summary">模式提取与向量模型可稍后配置。</span></summary>
          <div class="dsh-model-columns">
            <label>通用模型<input name="model" placeholder="沿用原文提取模型" autocomplete="off">
              <span class="dsh-setup-hint">默认与提取模型一致。</span></label>
            <label>模式提取模型<input name="pattern_semantic_model" placeholder="推荐 zai-org/GLM-5.3" autocomplete="off">
              <span class="dsh-setup-hint">填写后用于比较长期模式候选。留空时使用本地判断。</span></label>
          </div>
          <section class="dsh-embedding" aria-labelledby="dsh-embedding-title">
            <div class="dsh-embedding-heading">
              <h3 id="dsh-embedding-title">向量模型（Embedding）</h3>
              <label class="dsh-embedding-toggle">启用向量匹配<input name="embedding_enabled" type="checkbox" role="switch"></label>
            </div>
            <p>在已确认的事件中，找出说法不同、意思相近的经历。</p>
            <p class="dsh-setup-hint">沿用上方的 API 地址和密钥。</p>
            <fieldset class="dsh-embedding-fields" data-embedding-fields>
              <div class="dsh-model-columns dsh-embedding-columns">
                <label>向量模型 ID<input name="embedding_model" autocomplete="off" required></label>
                <label>向量维度<input name="embedding_dimensions" type="number" min="1" step="1" placeholder="服务商默认"></label>
              </div>
              <button type="button" data-test="embedding" class="wb-button quiet">测试向量连接</button>
            </fieldset>
            <p data-embedding-status class="dsh-setup-hint" role="status" aria-live="polite"></p>
          </section>
          <details class="workbench-disclosure dsh-model-options">
            <summary>更多模型选项</summary>
            <label class="dsh-check"><input name="enabled" type="checkbox"> 启用模型</label>
            <label class="dsh-check"><input name="network_enabled" type="checkbox"> 开启模型网络连接</label>
            <label class="dsh-check"><input name="enable_thinking" type="checkbox"> 通用模型使用思考模式</label>
            <label class="dsh-check"><input name="extraction_enable_thinking" type="checkbox"> 原文提取使用思考模式</label>
            <label class="dsh-check"><input name="pattern_semantic_enable_thinking" type="checkbox"> 模式比较使用思考模式</label>
          </details>
        </details>
      </fieldset></div>
      <footer class="dsh-setup-footer">
        <p class="dsh-setup-hint">连接测试只发送示例文本。</p>
        <p data-model-status class="dsh-setup-hint" role="status" aria-live="polite"></p>
        <button type="button" data-test="extraction" class="wb-button quiet">测试连接</button>
        <button type="submit" class="wb-button light">保存并继续</button>
      </footer>
    </form>
    <section id="dsh-model-host" role="tabpanel" aria-labelledby="dsh-tab-host" hidden>
      <h3>使用 DSH 模型</h3>
      <p class="dsh-setup-description">当前 DSH 入口没有向工作台提供已配置的模型。你可以填入同一家服务商的 API 地址和模型 ID。</p>
      <div class="dsh-setup-footer"><button type="button" data-model-return class="wb-button light">返回配置</button></div>
    </section>
    <section id="dsh-model-ai" role="tabpanel" aria-labelledby="dsh-tab-ai" hidden>
      <h3>请 AI 帮你查配置</h3>
      <p class="dsh-setup-description">复制提示词，粘贴到 DSH 对话，再把查到的配置填回这里。</p>
      <section class="dsh-model-prompt" aria-labelledby="dsh-prompt-title">
        <div class="dsh-prompt-toolbar">
          <h4 id="dsh-prompt-title">提示词预览</h4>
          <div class="dsh-prompt-actions">
            <span data-copy-status role="status"></span>
            <button type="button" class="dsh-prompt-copy" data-copy-prompt aria-label="复制提示词" title="复制提示词"></button>
          </div>
        </div>
        <pre tabindex="0" aria-label="提示词正文"><code data-prompt-preview></code></pre>
      </section>
      <p class="dsh-setup-hint">向量模型可以稍后填写。API 密钥请直接填在工作台的设置中。</p>
      <div class="dsh-setup-footer">
        <button type="button" data-model-return class="wb-button quiet">返回配置</button>
      </div>
    </section>`;

  const privacyMarkup = `
    <form id="dsh-privacy-form">
      <p class="dsh-setup-hint" data-privacy-tested hidden>模型连接已测试</p>
      <p class="dsh-setup-description">提取记忆时，选中的原文片段会发给你配置的模型。</p>
      <dl class="dsh-consent-summary">
        <div><dt>发送给</dt><dd data-consent-recipient></dd></div>
        <div><dt>发送内容</dt><dd>选中的原文片段</dd></div>
        <div><dt>保存位置</dt><dd data-consent-directory></dd></div>
      </dl>
      <label class="dsh-check"><input name="allow_raw_source" type="checkbox"> 我允许向此模型发送选中的原文，用于提取记忆。</label>
      <details class="workbench-disclosure" data-privacy-details>
        <summary>更多隐私设置</summary>
        <label class="dsh-check"><input name="forbid_person_name_outbound" type="checkbox"> 禁止外发已知人物的真实姓名</label>
        <p class="dsh-setup-hint">也适用于 MCP 工具读取。未识别的人名仍可能出现在片段中。</p>
      </details>
      <footer class="dsh-setup-footer">
        <p data-privacy-status class="dsh-setup-hint" role="status" aria-live="polite"></p>
        <button type="submit" class="wb-button light">确认</button>
      </footer>
    </form>`;

  window.installDshModelSetup = ({ dialog, request, showSection }) => {
    const modelSection = dialog.querySelector('[data-settings-section="model"]');
    const privacySection = dialog.querySelector('[data-settings-section="privacy"]');
    modelSection.innerHTML = modelMarkup;
    privacySection.innerHTML = privacyMarkup;
    const model = modelSection.querySelector('form');
    const privacy = privacySection.querySelector('form');
    const field = name => model.elements.namedItem(name);
    const privacyField = name => privacy.elements.namedItem(name);
    const status = model.querySelector('[data-model-status]');
    const vectorStatus = model.querySelector('[data-embedding-status]');
    const privacyStatus = privacy.querySelector('[data-privacy-status]');
    const modelFields = model.querySelector('[data-model-fields]');
    const vectorFields = model.querySelector('[data-embedding-fields]');
    const advanced = model.querySelector('[data-model-advanced]');
    const modelButtons = model.querySelectorAll('button[data-test], button[type="submit"]');
    const privacyOptions = [...privacy.querySelectorAll('input[type="checkbox"]')];
    const confirm = privacy.querySelector('button[type="submit"]');
    const tabs = [...modelSection.querySelectorAll('[role="tab"]')];
    const copyStatus = modelSection.querySelector('[data-copy-status]');
    const providerField = field('provider');
    const customProviderLabel = model.querySelector('[data-custom-provider]');
    providerField.replaceChildren(
      ...Array.from(providerPresets, ([id, preset]) => new Option(preset.label, id)),
      new Option('自定义（OpenAI 兼容）', customProvider),
    );
    let configuration = null;
    let testedExtraction = false;
    let modelBusy = false;
    let privacyRead = 0;
    let modelRead = 0;
    let fromInsights = false;
    let copyAttempt = 0;
    let copyFeedbackTimer;

    function clearCopyFeedback() {
      copyAttempt++;
      clearTimeout(copyFeedbackTimer);
      copyStatus.textContent = '';
    }

    function selectTab(selected, focus = false) {
      clearCopyFeedback();
      for (const tab of tabs) {
        const active = tab === selected;
        tab.setAttribute('aria-selected', String(active));
        tab.tabIndex = active ? 0 : -1;
        document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
      }
      if (focus) selected.focus();
    }

    tabs.forEach((tab, index) => {
      tab.onclick = () => selectTab(tab);
      tab.onkeydown = event => {
        const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1 }[event.key];
        if (target === undefined) return;
        event.preventDefault();
        tabs[(target + tabs.length) % tabs.length].focus();
      };
    });
    modelSection.querySelectorAll('[data-model-return]').forEach(button => {
      button.onclick = () => selectTab(tabs[0], true);
    });
    modelSection.querySelector('[data-prompt-preview]').textContent = modelPrompt;
    modelSection.querySelector('[data-copy-prompt]').onclick = async () => {
      clearCopyFeedback();
      const attempt = copyAttempt;
      const copied = await window.workbenchCopy.writeClipboard(modelPrompt, dialog).then(() => true, () => false);
      if (attempt !== copyAttempt) return;
      copyStatus.textContent = copied ? '已复制' : '复制失败，可选中正文复制。';
      if (copied) copyFeedbackTimer = setTimeout(clearCopyFeedback, 1800);
    };

    function renderFormState() {
      modelFields.disabled = !configuration || modelBusy;
      vectorFields.disabled = !field('embedding_enabled').checked;
      for (const button of modelButtons) {
        button.disabled = !configuration || modelBusy ||
          (button.dataset.test === 'embedding' && vectorFields.disabled);
      }
    }

    function providerName() {
      return providerField.value === customProvider ? field('provider_name').value.trim() : providerField.value;
    }

    function baseUrl() {
      return field('base_url').value.trim().replace(/\/+$/, '');
    }

    function canUseSavedKey() {
      return Boolean(configuration?.has_api_key &&
        providerName() === configuration.model.provider &&
        baseUrl() === configuration.model.base_url);
    }

    function renderKeyHint() {
      const saved = canUseSavedKey();
      field('api_key').placeholder = saved ? '留空保留已保存的密钥' : '在此输入 API 密钥';
      model.querySelector('#dsh-key-status').textContent = saved ? '密钥已保存。' : '';
    }

    function renderProviderField() {
      const custom = providerField.value === customProvider;
      customProviderLabel.hidden = !custom;
      field('provider_name').disabled = !custom;
    }

    function fillThinkingSettings(data) {
      field('enable_thinking').checked = data.model.enable_thinking;
      field('extraction_enable_thinking').checked = data.extraction_model.enable_thinking;
      field('pattern_semantic_enable_thinking').checked = data.pattern_semantic_model.enable_thinking;
    }

    providerField.onchange = () => {
      if (!configuration) return;
      const preset = providerPresets.get(providerField.value);
      const storedProvider = configuration.model.provider;
      const usingStoredProvider = preset ? providerField.value === storedProvider : !providerPresets.has(storedProvider);
      if (!preset) field('provider_name').value = usingStoredProvider ? storedProvider : 'openai-compatible';
      field('base_url').value = usingStoredProvider ? configuration.model.base_url : preset?.baseUrl || '';
      field('extraction_model').value = usingStoredProvider ? configuration.extraction_model.model : preset?.model || '';
      field('api_key').value = '';
      if (usingStoredProvider) fillThinkingSettings(configuration);
      else thinkingFields.forEach(name => {
        field(name).checked = providerField.value === 'siliconflow' && name !== 'pattern_semantic_enable_thinking';
      });
      renderProviderField();
      renderKeyHint();
    };

    function fill(data) {
      configuration = data;
      const provider = data.model.provider;
      const knownProvider = providerPresets.has(provider);
      providerField.value = knownProvider ? provider : customProvider;
      field('provider_name').value = knownProvider ? '' : provider;
      field('base_url').value = data.model.base_url || '';
      renderProviderField();
      field('model').value = data.model_override || '';
      field('extraction_model').value = data.extraction_model.model || '';
      field('pattern_semantic_model').value = data.pattern_semantic_enabled ? data.pattern_semantic_model.model : '';
      field('pattern_semantic_model').placeholder = data.pattern_semantic_model_override || '推荐 zai-org/GLM-5.3';
      field('api_key').value = '';
      renderKeyHint();
      for (const name of ['enabled', 'network_enabled']) field(name).checked = data.model[name];
      fillThinkingSettings(data);
      field('embedding_enabled').checked = data.embedding.enabled;
      field('embedding_model').value = data.embedding.model;
      field('embedding_dimensions').value = data.embedding.dimensions ?? '';
      renderFormState();
    }

    async function openModel({ embedding = false } = {}) {
      const read = ++modelRead;
      fromInsights = embedding;
      configuration = null;
      testedExtraction = false;
      vectorStatus.textContent = '';
      selectTab(tabs[0]);
      advanced.open = embedding;
      renderFormState();
      status.textContent = '读取模型配置…';
      try {
        const data = await request('/api/model/settings');
        if (read !== modelRead) return;
        fill(data);
        status.textContent = '';
        if (embedding && !modelSection.hidden) field('embedding_enabled').focus();
      } catch (error) {
        if (read === modelRead) status.textContent = error.message;
      }
    }

    function connectionFields() {
      return {
        provider: providerName(),
        base_url: baseUrl(),
        api_key: field('api_key').value,
        extraction_model: field('extraction_model').value,
      };
    }

    function vectorOptions() {
      return {
        embedding_enabled: field('embedding_enabled').checked,
        embedding_model: field('embedding_model').value,
        embedding_dimensions: field('embedding_dimensions').value === '' ? null : field('embedding_dimensions').valueAsNumber,
      };
    }

    function checkKey(statusNode) {
      if (field('api_key').value.trim()) return true;
      if (canUseSavedKey()) return true;
      statusNode.textContent = '请填写当前 API 地址对应的密钥。';
      field('api_key').focus();
      return false;
    }

    function testFields(kind) {
      const fields = ['provider', 'base_url', 'extraction_model'];
      if (providerField.value === customProvider) fields.push('provider_name');
      if (kind === 'embedding') fields.push('embedding_model', 'embedding_dimensions');
      return fields.every(name => field(name).reportValidity());
    }

    async function testConnection(kind) {
      const output = kind === 'embedding' ? vectorStatus : status;
      if (!configuration || modelBusy || !testFields(kind) || !checkKey(output)) return;
      modelBusy = true;
      renderFormState();
      output.textContent = '正在测试连接…';
      if (kind === 'extraction') testedExtraction = false;
      const read = modelRead;
      try {
        const result = await request('/__dsh/test-model-connection', {
          ...connectionFields(), ...(kind === 'embedding' ? vectorOptions() : {}), kind,
        });
        if (read !== modelRead) return;
        if (kind === 'extraction') testedExtraction = true;
        output.textContent = kind === 'embedding' ? `向量连接成功 · ${result.dimensions} 维` : '提取连接成功';
      } catch (error) {
        if (read === modelRead) output.textContent = error.message;
      } finally {
        modelBusy = false;
        renderFormState();
      }
    }

    model.querySelectorAll('[data-test]').forEach(button => {
      button.onclick = () => void testConnection(button.dataset.test);
    });
    model.oninput = event => {
      const name = event.target.name;
      if (['provider', 'provider_name', 'base_url', 'extraction_model', 'api_key'].includes(name)) {
        testedExtraction = false;
        status.textContent = '';
        vectorStatus.textContent = '';
        renderKeyHint();
      }
      if (name?.startsWith('embedding_')) vectorStatus.textContent = '';
      renderFormState();
    };

    model.onsubmit = async event => {
      event.preventDefault();
      if (!configuration || modelBusy || !checkKey(status)) return;
      const patternModel = field('pattern_semantic_model').value.trim();
      const body = { ...connectionFields(), model: field('model').value };
      const recipientChanged = body.provider !== configuration.model.provider ||
        body.base_url !== configuration.model.base_url ||
        body.extraction_model.trim() !== configuration.extraction_model.model;
      const allowContinue = fromInsights && configuration.has_api_key && !recipientChanged;
      if (patternModel || configuration.pattern_semantic_enabled) {
        body.pattern_semantic_model = patternModel;
        body.pattern_semantic_enabled = Boolean(patternModel);
      }
      if (field('embedding_model').value.trim()) Object.assign(body, vectorOptions());
      else body.embedding_enabled = false;
      for (const name of ['enabled', 'network_enabled', ...thinkingFields]) {
        body[name] = field(name).checked;
      }
      if (recipientChanged) body.network_enabled = false;
      modelBusy = true;
      renderFormState();
      status.textContent = '保存中…';
      const read = modelRead;
      try {
        const data = await request('/api/model/settings', body);
        if (read !== modelRead) return;
        fill(data);
        status.textContent = '模型配置已保存';
        window.dispatchEvent(new CustomEvent('workbench:model-setup-saved', {detail:{hasApiKey:data.has_api_key}}));
        if (allowContinue) dialog.close('model-saved');
        else await showSection('privacy');
      } catch (error) {
        if (read === modelRead) status.textContent = error.message;
      } finally {
        modelBusy = false;
        renderFormState();
      }
    };

    async function openPrivacy() {
      const read = ++privacyRead;
      confirm.disabled = true;
      privacyOptions.forEach(input => { input.disabled = true; });
      privacyStatus.textContent = '读取原文授权…';
      privacy.querySelector('[data-privacy-tested]').hidden = !testedExtraction;
      privacy.querySelector('[data-consent-directory]').textContent =
        window.dshLiveWorkbench.state.runtime_directory || '本机记忆库';
      try {
        const [settings, data] = await Promise.all([
          configuration || request('/api/model/settings'),
          request('/api/privacy/settings'),
        ]);
        if (read !== privacyRead) return;
        const provider = providerPresets.get(settings.model.provider)?.label || settings.model.provider;
        privacy.querySelector('[data-consent-recipient]').textContent = `${provider} · ${settings.extraction_model.model}`;
        privacyField('allow_raw_source').checked = Boolean(
          data.privacy.allow_raw_source && settings.model.network_enabled && !data.policy?.policy_confirmation_required
        );
        privacyField('forbid_person_name_outbound').checked = Boolean(data.privacy.forbid_person_name_outbound);
        privacyStatus.textContent = '';
        privacyOptions.forEach(input => { input.disabled = false; });
        confirm.disabled = false;
      } catch (error) {
        if (read === privacyRead) privacyStatus.textContent = error.message;
      }
    }

    privacy.onsubmit = async event => {
      event.preventDefault();
      if (confirm.disabled) return;
      confirm.disabled = true;
      privacyOptions.forEach(input => { input.disabled = true; });
      privacyStatus.textContent = '保存中…';
      const allowed = privacyField('allow_raw_source').checked;
      try {
        if (allowed) {
          const settings = configuration || await request('/api/model/settings');
          if (!settings.has_api_key) throw Error('请先在模型配置中保存 API 密钥。');
          if (!settings.model.enabled || !settings.model.network_enabled) {
            configuration = await request('/api/model/settings', { enabled: true, network_enabled: true });
          }
        }
        await request('/api/privacy/settings', {
          model_enabled: allowed, network_enabled: allowed,
          allow_raw_source: allowed, acknowledge_policy: allowed,
          forbid_person_name_outbound: privacyField('forbid_person_name_outbound').checked,
        });
        privacyStatus.textContent = allowed ? '原文授权已保存' : '本地设置已保存';
        dialog.close('privacy-saved');
      } catch (error) {
        privacyStatus.textContent = error.message;
      } finally {
        privacyOptions.forEach(input => { input.disabled = false; });
        confirm.disabled = false;
      }
    };
    dialog.addEventListener('close', () => {
      clearCopyFeedback();
      modelRead++;
      privacyRead++;
      configuration = null;
      testedExtraction = false;
      field('api_key').value = '';
    });
    return { openModel, openPrivacy };
  };
})();

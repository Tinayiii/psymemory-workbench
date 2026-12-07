"use strict";

// Optional, read-only product view for the private human-reviewed extraction snapshot.
(() => {
  const endpoint = "/api/experimental/reviewed-extraction";
  const nav = document.querySelector('[data-view="reviewed"]');
  const list = document.querySelector("#reviewed-preview-list");
  const excludedList = document.querySelector("#reviewed-preview-excluded-list");
  const filter = document.querySelector("#reviewed-preview-filter");
  const count = document.querySelector("#reviewed-preview-count");
  let snapshot = null;

  function element(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = value;
    return node;
  }

  function typeLabel(item) {
    const types = {
      thoughts: "事件理解", meaning: "事件意义", emotion_chain: "情绪链", person: "人物", activity: "活动",
      place: "地点", phrase: "话语", object: "物品", routine: "习惯",
      body_action: "身体动作", value: "价值观", memory: "记忆", music: "音乐",
      sound: "声音", video: "视频",
    };
    return types[item.field_type] || item.field_type || item.kind;
  }

  function fieldCard(item) {
    const style = item.kind === "候选洞察" ? "insight-card" : item.kind === "资源候选" ? "resource-card" : item.kind === "人生回答" ? "answer-card" : "reviewed-understanding-card";
    const card = element("article", `${style} reviewed-field-card`);
    const heading = element("div", "reviewed-field-heading");
    heading.append(element("span", "reviewed-field-kind", item.kind));
    heading.append(element("span", "ui-badge", typeLabel(item)));
    heading.append(element("span", `reviewed-decision ${item.decision === "修改" ? "revised" : "kept"}`, item.decision === "修改" ? "人工修订" : "人工保留"));
    card.append(heading);
    card.append(element("p", "reviewed-field-content", item.display_content));
    if (item.evidence) {
      const evidence = element("details", "reviewed-field-evidence");
      evidence.append(element("summary", "", item.kind === "资源候选" ? "查看原表的使用与效果证据" : "查看原表的提取依据"));
      evidence.append(element("p", "", item.evidence));
      card.append(evidence);
    }
    if (item.decision === "修改") {
      const original = element("details", "reviewed-field-original");
      original.append(element("summary", "", "查看修改前的模型输出"));
      original.append(element("p", "", item.old_extracted));
      card.append(original);
    }
    if (item.note) card.append(element("p", "reviewed-field-note", `你的备注：${item.note}`));
    return card;
  }

  function renderInlinePanels(included) {
    const definitions = [
      ["events", included],
      ["insights", included.filter((item) => item.kind === "候选洞察")],
      ["resources", included.filter((item) => item.kind === "资源候选")],
      ["answers", included.filter((item) => item.kind === "人生回答")],
    ];
    for (const [name, items] of definitions) {
      const panel = document.querySelector(`#reviewed-inline-${name}`);
      const target = panel?.querySelector(".reviewed-inline-list");
      if (!panel || !target) continue;
      target.replaceChildren();
      const grouped = new Map();
      for (const item of items) {
        const key = `${item.sample}\u0000${item.event}`;
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key).push(item);
      }
      for (const eventItems of grouped.values()) {
        const first = eventItems[0];
        const eventCard = element("section", "reviewed-event-card");
        const heading = element("div", "reviewed-event-heading");
        heading.append(element("span", "reviewed-sample", first.sample));
        heading.append(element("h3", "", first.event));
        eventCard.append(heading);
        const cards = element("div", "reviewed-field-list");
        eventItems.forEach((item) => cards.append(fieldCard(item)));
        eventCard.append(cards);
        if (first.source) {
          const source = element("details", "reviewed-source");
          source.append(element("summary", "", "查看日记原文"));
          source.append(element("pre", "", first.source));
          eventCard.append(source);
        }
        target.append(eventCard);
      }
      panel.querySelector(".reviewed-inline-count").textContent = name === "events" ? `${grouped.size} 个事件` : `${items.length} 条`;
      panel.hidden = !items.length;
    }
  }

  function render() {
    if (!snapshot || !list || !excludedList || !filter || !count) return;
    list.replaceChildren();
    excludedList.replaceChildren();
    const selected = filter.value;
    const included = snapshot.items.filter((item) => ["保留", "修改"].includes(item.decision));
    renderInlinePanels(included);
    const visible = included.filter((item) => selected === "all" || item.kind === selected);
    const groups = new Map();
    for (const item of visible) {
      const key = `${item.sample}\u0000${item.event}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    for (const items of groups.values()) {
      const first = items[0];
      const section = element("section", "reviewed-event-card");
      const heading = element("div", "reviewed-event-heading");
      heading.append(element("span", "reviewed-sample", first.sample));
      heading.append(element("h2", "", first.event));
      section.append(heading);
      const cards = element("div", "reviewed-field-list");
      items.forEach((item) => cards.append(fieldCard(item)));
      section.append(cards);
      if (first.source) {
        const source = element("details", "reviewed-source");
        source.append(element("summary", "", "查看日记原文"));
        source.append(element("pre", "", first.source));
        section.append(source);
      }
      list.append(section);
    }
    const excluded = snapshot.items.filter((item) => !["保留", "修改"].includes(item.decision));
    for (const item of excluded) {
      const row = element("div", "reviewed-excluded-row");
      row.append(element("strong", "", `${item.sample} · ${item.event} · ${item.kind}`));
      row.append(element("span", "", `${item.decision}：${item.old_extracted}`));
      if (item.note) row.append(element("small", "", `你的备注：${item.note}`));
      excludedList.append(row);
    }
    count.textContent = `当前 ${visible.length} 条 · 共 ${included.length} 条保留／修订 · ${excluded.length} 条删除／待定`;
    if (!visible.length) list.append(element("p", "reviewed-preview-empty", "此类型暂无保留或修订的内容。"));
  }

  filter?.addEventListener("change", render);
  window.reviewedPreview = { render };
  fetch(endpoint, { cache: "no-store" }).then(async (response) => {
    if (response.status === 404) return;
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.schema !== "reviewed-extraction-preview-v1" || data.total !== 52 || !Array.isArray(data.items)) {
      throw new Error("人工复核预览格式不匹配");
    }
    snapshot = data;
    nav.hidden = false;
    render();
    if (window.location.hash === "#reviewed") nav.click();
  }).catch(() => {
    if (list) list.append(element("p", "reviewed-preview-empty", "人工复核预览暂时不可用。"));
  });
})();

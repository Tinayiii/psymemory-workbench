/* Keep the full read model searchable while mounting the current graph view. */
function projectGraphLocal() {
  'use strict';
  if (!window.dshLiveWorkbench) return;
  const model = window.networkReferenceModel;
  const fullNodes = model.nodes, fullEdges = model.edges, {byId} = model;
  const query = new URLSearchParams(location.search);
  const page = Math.max(0, Math.min(1000, Number(query.get('graph_page')) || 0));
  const pageSize = 36;
  const kinds = [
    ['person', '人物'], ['resource', '资源'], ['answer', '人生价值阐述'],
    ['pattern', '长期模式'], ['schema', '图式'],
  ];
  const l2Kinds = new Set(kinds.map(([kind]) => kind));
  const longTerm = fullNodes.filter(node => node.level === 'l2' && l2Kinds.has(node.kind)
    && (node.kind !== 'person' || (node.identityConfirmed ?? node.status === 'confirmed')));
  const l2Ids = new Set(longTerm.map(node => node.id));
  const dateKey = node => /^\d{4}/.test(node.date || '') ? node.date : '';
  const recent = (a, b) => dateKey(b).localeCompare(dateKey(a)) || a.id.localeCompare(b.id);
  const events = [...model.events].sort(recent);
  const evidenceByEvent = new Map(), evidenceByMemory = new Map(), incident = new Map();
  const currentEvidence = new Set();
  function append(map, id, value) {
    if (!map.has(id)) map.set(id, []);
    map.get(id).push(value);
  }
  for (const edge of fullEdges) {
    append(incident, edge.a, edge);
    append(incident, edge.b, edge);
    if (edge.evidence === false || edge.pending || ['stale', 'needs_review'].includes(edge.reviewStatus)) continue;
    const memoryId = l2Ids.has(edge.a) ? edge.a : l2Ids.has(edge.b) ? edge.b : null;
    const eventId = memoryId === edge.a ? edge.b : edge.a;
    if (memoryId && byId.get(eventId)?.level === 'event') {
      currentEvidence.add(edge);
      append(evidenceByMemory, memoryId, eventId);
      append(evidenceByEvent, eventId, memoryId);
    }
  }
  for (const [id, evidence] of evidenceByMemory) {
    evidenceByMemory.set(id, [...new Set(evidence)].sort((a, b) => recent(byId.get(a), byId.get(b))));
  }
  for (const [id, memories] of evidenceByEvent) evidenceByEvent.set(id, [...new Set(memories)]);
  for (const node of fullNodes) {
    node.graphTier = l2Ids.has(node.id) ? 1 : node.level === 'event' ? (evidenceByEvent.has(node.id) ? 2 : 3)
      : node.level === 'element' ? 4 : null;
  }

  const byKind = kinds.map(([kind]) => longTerm.filter(node => node.kind === kind).sort((a, b) =>
    Number(evidenceByMemory.has(b.id)) - Number(evidenceByMemory.has(a.id))
    || a.title.localeCompare(b.title, 'zh') || a.id.localeCompare(b.id)));
  // Give each type a slot before adding more entries from any type.
  const rankedMemories = [];
  for (let index = 0; byKind.some(row => index < row.length); index++) {
    for (const row of byKind) if (row[index]) rankedMemories.push(row[index]);
  }
  const linkedCount = evidenceByEvent.size;
  const ordinary = events.filter(node => node.graphTier === 3);
  function sceneForIds(ids) {
    const visible = new Set(ids);
    const edges = new Set();
    for (const id of visible) {
      for (const edge of incident.get(id) || []) {
        if (visible.has(edge.a) && visible.has(edge.b)) edges.add(edge);
      }
    }
    return {nodes: [...visible].map(id => byId.get(id)).filter(Boolean), edges: [...edges]};
  }

  function overviewScene(capacity = 60) {
    // Keep space for both kinds of event, even when long-term memories exceed the capacity.
    const linkedReserve = Math.min(linkedCount, Math.max(1, Math.floor(capacity / 3)));
    const ordinaryReserve = Math.min(ordinary.length, Math.max(1, Math.floor(capacity / 9)));
    const memories = rankedMemories.slice(0, capacity - linkedReserve - ordinaryReserve);
    const free = capacity - memories.length;
    const ordinaryLimit = Math.min(ordinary.length, 24, Math.max(ordinaryReserve, Math.ceil(free / 3), free - linkedCount));
    const linkedLimit = free - ordinaryLimit;
    const chosenEvidence = new Set();
    for (const memory of memories) {
      if (chosenEvidence.size >= linkedLimit) break;
      const ids = evidenceByMemory.get(memory.id) || [];
      if (ids.length && !ids.some(id => chosenEvidence.has(id))) chosenEvidence.add(ids[0]);
    }
    for (const memory of memories) {
      for (const id of evidenceByMemory.get(memory.id) || []) {
        if (chosenEvidence.size >= linkedLimit) break;
        chosenEvidence.add(id);
      }
      if (chosenEvidence.size >= linkedLimit) break;
    }
    const remaining = ordinary.slice(0, Math.min(24, free - chosenEvidence.size));
    const scene = sceneForIds([...memories.map(node => node.id), ...chosenEvidence, ...remaining.map(node => node.id)]);
    scene.edges = scene.edges.filter(edge => currentEvidence.has(edge));
    return scene;
  }

  const eventFor = node => node.level === 'event' ? node : byId.get(node.parentId);
  function focusScene(node) {
    const event = eventFor(node);
    if (event) {
      return sceneForIds([
        event.id, ...(event.children || []), ...(evidenceByEvent.get(event.id) || []),
        ...(event.memoryIds || []), ...[...(event.relatedIds || []), ...(event.reviewRelatedIds || [])].slice(0, 24),
      ]);
    }
    const evidence = evidenceByMemory.get(node.id) || [];
    const related = [...new Set([...evidence, ...(node.events || [])])].slice(0, pageSize);
    return sceneForIds([node.id, ...related]);
  }

  const groups = [];
  function addEventGroups(kind, map) {
    for (const [label, ids] of map) {
      const eventIds = [...new Set(ids)];
      groups.push({key: kind + ':' + label, kind, label, eventIds, count: eventIds.length});
    }
  }
  const byYear = new Map(), byPerson = new Map(), byTheme = new Map();
  for (const event of events) {
    append(byYear, /^\d{4}/.exec(event.date || '')?.[0] || '时间待确认', event.id);
    const raw = event.raw || {};
    for (const field of ['tags', 'topic_tags', 'themes']) {
      if (!Array.isArray(raw[field])) continue;
      for (const tag of raw[field]) if (typeof tag === 'string' && tag.trim()) append(byTheme, tag.trim(), event.id);
    }
  }
  for (const memory of model.memories) {
    for (const id of memory.events || []) {
      if (memory.kind === 'person' && l2Ids.has(memory.id)) append(byPerson, memory.title, id);
      for (const tag of memory.tags || []) if (typeof tag === 'string' && tag.trim()) append(byTheme, tag.trim(), id);
    }
  }
  if (!byTheme.size && events.length) byTheme.set('未归类事件', events.map(event => event.id));
  addEventGroups('year', byYear);
  addEventGroups('person', byPerson);
  addEventGroups('theme', byTheme);

  function addMemoryGroup(kind, memoryKind, label, memories) {
    groups.push({
      key: kind + ':' + memoryKind, kind, label, memoryKind, memoryIds: memories.map(node => node.id),
      eventIds: [...new Set(memories.flatMap(node => node.events || []))],
      count: memories.length,
    });
  }
  const facts = fullNodes.filter(node => node.level === 'l1' && node.kind === 'basic_fact');
  if (facts.length) addMemoryGroup('l1', 'basic_information', '基础信息', facts);
  kinds.forEach(([kind, label], index) => addMemoryGroup('l2', kind, label, byKind[index]));
  const profiles = fullNodes.filter(node => node.level === 'l3' && node.kind === 'profile');
  if (profiles.length) addMemoryGroup('l3', 'profile', '用户动态画像', profiles);
  for (const node of fullNodes.filter(node => node.level === 'schema')) {
    groups.push({key: 'schema:' + node.raw.schema_id, kind: 'schema', label: node.title,
      nodeIds: [node.id], clueIds: node.clues, eventIds: node.events, count: node.clues.length});
  }
  const rank = {l1:0, l2:1, l3:2, schema:3, year:4, person:5, theme:6};
  groups.sort((a, b) => rank[a.kind] - rank[b.kind] || b.count - a.count || a.label.localeCompare(b.label, 'zh'));
  const active = groups.find(group => group.key === query.get('graph_group')) || null;
  const focused = byId.get(query.get('graph_node')) || null;
  const overview = !active && !focused;
  let scene;
  const batch = ids => ids.slice(page * pageSize, (page + 1) * pageSize);
  if (focused) {
    scene = focusScene(focused);
  } else if (active?.kind === 'schema') {
    const ids = batch(active.clueIds);
    scene = sceneForIds([...active.nodeIds, ...ids.map(id => byId.get(id)?.parentId).filter(Boolean)]);
  } else if (active?.memoryIds) {
    const ids = batch(active.memoryIds);
    const related = [...new Set(ids.flatMap(id => byId.get(id)?.events || []))].slice(0, pageSize);
    scene = sceneForIds([...ids, ...related]);
  } else if (active) {
    const ids = batch(active.eventIds.filter(id => byId.has(id)).sort((a, b) => recent(byId.get(a), byId.get(b))));
    const related = [...new Set(ids.flatMap(id => evidenceByEvent.get(id) || []))].slice(0, 16);
    scene = sceneForIds([...related, ...ids]);
  } else {
    scene = overviewScene();
  }
  model.nodes = scene.nodes;
  model.edges = scene.edges;
  model.graphCatalog = {
    groups, active, focusedNodeId: focused?.id || null, page, overview, fullNodes, fullEdges,
    overviewScene, focusScene, evidenceByEvent,
    visibleEventCount: scene.nodes.filter(node => node.level === 'event').length,
    hasMore: Boolean(active && active.count > (page + 1) * pageSize),
  };
  if (typeof document !== 'undefined') {
    document.getElementById('stage')?.classList.toggle('graph-group-mode', overview);
  }
}
window.projectGraphLocal = projectGraphLocal;
projectGraphLocal();

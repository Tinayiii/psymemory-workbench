/* Throwaway typed graph: fictional data only; no inference from screenshot edges. */
(() => {
  const content = window.networkReferenceContent;
  const colors = {event:'#f4f3ee',person:'#99ccee',resource:'#9acbb2',answer:'#e4ca94',pattern:'#bcb4e8',
    who:'#99ccee',fact:'#bbbfc7',emotion:'#d5a99d',body:'#a2c6c3',thought:'#b8b4d8',behavior:'#b5c398',meaning:'#e4ca94',insight:'#daa9ce',attachment:'#bdc1c6'};
  const names = {event:'事件',person:'人物',resource:'资源',answer:'人生回答',pattern:'长期模式',who:'参与人物',fact:'事实',emotion:'感受',body:'身体感受',thought:'想法',behavior:'行为',meaning:'事件理解',insight:'候选洞察',attachment:'图片'};
  const nodes = [], edges = [], edgeKeys = new Set();
  const addEdge = (a,b,kind='relation',pending=false) => {
    const key = [a,b].sort().join('|');
    if (edgeKeys.has(key)) return;
    edgeKeys.add(key); edges.push({id:key,a,b,kind,pending});
  };
  const events = content.eventDetails.map((detail,index) => {
    const base = content.events[index] || {};
    return { ...base,...detail,title:detail.title || base.title,text:detail.text || base.text,
      source:'示例日记',level:'event',kind:'event',status:'confirmed',children:[],memoryIds:[] };
  });
  const memories = content.memories.map(memory => ({...memory,level:'l2',status:memory.status || 'confirmed'}));
  const eventMap = new Map(events.map(event => [event.id,event]));
  memories.forEach((memory,index) => {
    const parents = memory.events.map(id => eventMap.get(id));
    const angle = index * 2.39996;
    memory.x = parents.reduce((s,p) => s + p.x,0) / parents.length + Math.cos(angle) * 78;
    memory.y = parents.reduce((s,p) => s + p.y,0) / parents.length + Math.sin(angle) * 75;
    parents.forEach(parent => { parent.memoryIds.push(memory.id); addEdge(parent.id,memory.id,'memory',memory.status === 'pending'); });
    memory.radius = 14 + Math.min(3,Math.sqrt(parents.length));
  });
  // Small deterministic separation keeps L2 hubs away from event cores; no running simulation.
  for (let pass=0;pass<90;pass++) {
    memories.forEach(memory => {
      [...events,...memories].forEach(other => {
        if (memory === other) return;
        const dx = memory.x - other.x,dy = memory.y - other.y,d = Math.hypot(dx,dy) || 1;
        const min = other.level === 'l2' ? 105 : 95;
        if (d < min) { memory.x += dx / d * (min - d) * .12; memory.y += dy / d * (min - d) * .12; }
      });
      memory.x = Math.max(70,Math.min(1130,memory.x)); memory.y = Math.max(75,Math.min(590,memory.y));
    });
  }
  events.forEach(event => event.related.forEach(id => addEdge(event.id,id,'event')));
  events.forEach((event,eventIndex) => {
    const eventLinks = edges.filter(edge => edge.kind === 'event' && (edge.a === event.id || edge.b === event.id));
    event.relatedIds = eventLinks.map(edge => edge.a === event.id ? edge.b : edge.a);
    event.confirmedMemoryIds = event.memoryIds.filter(id => memories.find(m => m.id === id).status === 'confirmed');
    event.connectionScore = event.relatedIds.length + event.confirmedMemoryIds.length * 2;
    event.radius = 4.5 + Math.min(6,Math.sqrt(event.connectionScore) * 1.55);
    nodes.push(event);
    function field(kind,title,value,{entityId=null,status='confirmed',basis=''}={}) {
      const child = {id:`${event.id}-${kind}-${event.children.length}`,level:'element',kind,title,value,
        parentId:event.id,entityId,status,basis,radius:kind === 'who' ? 3 : 2.5};
      event.children.push(child.id); nodes.push(child); addEdge(event.id,child.id,'element',status === 'pending');
      if (entityId) addEdge(child.id,entityId,'identity',status === 'pending');
      return child;
    }
    event.who.forEach(([name,id,status]) => field('who',name,name,{entityId:id,status:status || 'confirmed'}));
    event.facts.forEach((text,i) => field('fact',['发生了什么','情境与触发','经过与结果'][i] || '事实',text));
    event.feelings.forEach(text => field(/胸口|肩膀|呼吸/.test(text) ? 'body' : 'emotion',text,text));
    if (event.thought) field('thought','当时的想法',event.thought);
    if (event.behavior) field('behavior','当时的行为',event.behavior);
    if (event.meaning) field('meaning','当时的理解',event.meaning,{status:event.meaningPending ? 'pending' : 'confirmed'});
    if (event.insight) field('insight','面对评价时的自我怀疑',event.insight,{status:'pending',basis:event.basis});
    const photo = field('attachment','事件图片','来自参考图的展示缩略图');
    photo.photoIndex = event.photo; photo.crop = content.photos[event.photo]; photo.radius = 3;
    const children = event.children.map(id => nodes.find(n => n.id === id));
    children.forEach((child,index) => {
      const angle = index / children.length * Math.PI * 2 + eventIndex * 1.15;
      const distance = 38 + (index * 17 + eventIndex * 7) % 31;
      child.x = event.x + Math.cos(angle) * distance;
      child.y = event.y + Math.sin(angle) * distance * .76;
    });
  });
  nodes.push(...memories);
  nodes.forEach(node => { node.color = colors[node.kind]; node.typeName = names[node.kind]; });
  const byId = new Map(nodes.map(node => [node.id,node]));
  const allEventIdsFor = node => node.level === 'l2' ? node.events : [node.level === 'event' ? node.id : node.parentId];
  function contextFor(node) {
    if (!node) return null;
    const identity = node.kind === 'who' && node.entityId ? byId.get(node.entityId) : node;
    const result = new Set([node.id,identity.id]);
    if (identity.level === 'l2') {
      identity.events.forEach(id => {
        result.add(id);
        const event = byId.get(id);
        event.children.forEach(childId => { if (byId.get(childId).entityId === identity.id) result.add(childId); });
      });
    } else if (node.level === 'event') {
      [...node.children,...node.memoryIds,...node.relatedIds].forEach(id => result.add(id));
    } else {
      result.add(node.parentId);
      if (node.entityId) result.add(node.entityId);
    }
    return result;
  }
  window.networkReferenceModel = {width:1200,height:675,nodes,edges,events,memories,byId,colors,names,contextFor,allEventIdsFor};
})();

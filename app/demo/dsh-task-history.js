/* Task receipts belong to their source archive, never to a second workbench. */
(() => {
  'use strict';
  const live = window.dshLiveWorkbench;
  if (!live) return;
  const commands = new Map();
  async function request(path, body) {
    const url = new URL(path, location.origin);
    url.searchParams.set('store_id', live.storeId);
    const response = await fetch(url, {cache:'no-store', ...(body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,store_id:live.storeId})} : {})});
    const data = await response.json();
    if (!response.ok) throw Error(data.message || data.error || '无法读取提取结果，请重试');
    return data;
  }
  async function command(taskId, action, body = {}) {
    const key = JSON.stringify([taskId, action, body]);
    if (!commands.has(key)) commands.set(key, 'dsh-ui:' + crypto.randomUUID());
    const response = await request('/__dsh/write-history/' + encodeURIComponent(taskId) + '/' + action, {...body,idempotency_key:commands.get(key)});
    commands.delete(key);
    window.dispatchEvent(new CustomEvent('workbench:memory-changed'));
    return response;
  }
  window.dshArchiveTasks = {
    sources: sourceId => window.workbenchArchive.extractionSources(sourceId),
    async list(sourceId) {
      const response = await request('/__dsh/write-history?source_archive_id=' + encodeURIComponent(sourceId));
      return (response.items || []).filter(item => item.task.source_archive_id === sourceId);
    },
    source: sourceId => request('/__dsh/sources/' + encodeURIComponent(sourceId)),
    command,
    async sourceCommand(sourceId, action, body) {
      const key = JSON.stringify([sourceId,action,body]);
      if (!commands.has(key)) commands.set(key, 'dsh-ui:' + crypto.randomUUID());
      const result = await request('/__dsh/sources/' + encodeURIComponent(sourceId) + '/' + action, {...body,idempotency_key:commands.get(key)});
      commands.delete(key);window.dispatchEvent(new CustomEvent('workbench:memory-changed'));return result;
    },
    batchPlan: () => request('/__dsh/extraction-batches/plan'),
    startBatch: (batchId, sources, {retryPrevious=true}={}) => request('/__dsh/extraction-batches', {batch_id:batchId,sources,retry_previous:retryPrevious}),
    batchStatus: batchId => request('/__dsh/extraction-batches/' + encodeURIComponent(batchId)),
    overview: () => request('/__dsh/extraction-overview'),
    acknowledgeProgress: notice => request('/__dsh/extraction-overview/acknowledge', {notice}),
    retryProgress: tasks => request('/__dsh/extraction-overview/retry', {retry_tasks:tasks,command_id:crypto.randomUUID()}),
    settings: () => window.dispatchEvent(new CustomEvent('workbench:settings')),
  };
})();

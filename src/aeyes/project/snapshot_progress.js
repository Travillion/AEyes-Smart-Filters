function showSourceFailure(status, message, dashboardUrl) {
  status.textContent = message;
  if (!dashboardUrl || !message.includes('Accept source changes in Movie')) return;
  const link = document.createElement('a');
  link.href = dashboardUrl + '#movie';
  link.textContent = 'Accept source changes';
  status.append(' ', link);
}
async function regenerateWithProgress(path, token, body, status, showSnapshots) {
  const request_id = crypto.randomUUID();
  const payload = {...body, request_id};
  const post = (action, accept = 'application/json') => fetch(path, {
    method: 'POST',
    headers: {'X-AEyes-Token': token, 'Content-Type': 'application/json', 'Accept': accept},
    body: JSON.stringify({...payload, action}),
  });

  const stop = document.createElement('button');
  stop.type = 'button';
  stop.textContent = 'Stop';
  stop.disabled = true;
  status.after(stop);
  status.textContent = 'Checking for missing snapshots…';
  let reader;
  let pending = '';
  let count = '';
  let stopping = false;
  stop.onclick = async () => {
    stop.disabled = true;
    stopping = true;
    status.textContent = count ? count + '. Stopping…' : 'Stopping…';
    try {
      const response = await post('stop');
      if (!response.ok && stop.isConnected) {
        const error = await response.json();
        if (!stop.isConnected) return;
        throw Error(error.error || 'Could not stop snapshot regeneration.');
      }
    } catch (error) {
      if (!stop.isConnected) return;
      stopping = false;
      stop.disabled = false;
      status.textContent = count ? count + '. ' + error.message : error.message;
    }
  };

  try {
    const response = await post('regenerate', 'application/x-ndjson');
    if (!response.ok) {
      const error = await response.json();
      throw Error(error.error || 'Snapshot request failed.');
    }
    reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    while (true) {
      const {done, value} = await reader.read();
      if (done) throw Error('Snapshot progress connection closed before completion.');
      pending += value;
      const lines = pending.split('\n');
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.type === 'started') stop.disabled = false;
        if (event.type === 'error') throw Error(event.message || 'Snapshot regeneration failed.');
        if (event.type === 'stopped') {
          status.textContent = count ? count + '. Stopped.' : 'Snapshot regeneration stopped.';
          return;
        }
        if (event.type === 'done') {
          status.textContent = event.changed ? count : 'All selected snapshots are already available.';
          return;
        }
        if (event.type === 'progress') {
          count = event.completed + ' / ' + event.total + ' snapshots regenerated';
          status.textContent = stopping ? count + '. Stopping…' : count;
          if (event.ids.length) showSnapshots(event.ids);
        }
      }
    }
  } catch (error) {
    if (count) throw Error(count + '. ' + error.message);
    throw error;
  } finally {
    stop.remove();
    if (reader) await reader.cancel().catch(() => {});
  }
}

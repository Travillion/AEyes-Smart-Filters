async function regenerateWithProgress(path, token, body, status, showSnapshots) {
  status.textContent = 'Checking for missing snapshots…';
  const response = await fetch(path, {
    method: 'POST',
    headers: {
      'X-AEyes-Token': token,
      'Content-Type': 'application/json',
      'Accept': 'application/x-ndjson',
    },
    body: JSON.stringify({...body, action: 'regenerate'}),
  });
  if (!response.ok) {
    const error = await response.json();
    throw Error(error.error || 'Snapshot request failed.');
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  let count = '';
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) throw Error('Snapshot progress connection closed before completion.');
      pending += value;
      const lines = pending.split('\n');
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.type === 'error') throw Error(event.message || 'Snapshot regeneration failed.');
        if (event.type === 'done') {
          status.textContent = event.changed ? count : 'All selected snapshots are already available.';
          return;
        }
        if (event.type === 'progress') {
          count = event.completed + ' / ' + event.total + ' snapshots regenerated';
          status.textContent = count;
          if (event.ids.length) showSnapshots(event.ids);
        }
      }
    }
  } catch (error) {
    if (count) throw Error(count + '. ' + error.message);
    throw error;
  } finally {
    await reader.cancel().catch(() => {});
  }
}

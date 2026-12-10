// REST adapter: same interface as the local IndexedDB store.
// Enable it by setting <script>window.RFQ_API_BASE = '/api/rfq';</script> before app scripts load.
// Every endpoint below is a suggestion; change the paths to match your backend.

const base = () => String(window.RFQ_API_BASE || '/api/rfq').replace(/\/$/, '');
const json = (url, options = {}) => fetch(url, {credentials: 'same-origin', ...options, headers: {'Accept': 'application/json', ...(window.RFQ_API_NONCE ? {'X-WP-Nonce': window.RFQ_API_NONCE} : {}), ...(window.RFQ_API_TOKEN ? {'X-RFQ-Token': window.RFQ_API_TOKEN} : {}), ...(options.headers || {})}});

export async function uploadFile(file) {
  const data = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Could not read ' + file.name));
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.readAsDataURL(file);
  });
  const response = await json(`${base()}/media`, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name: file.name, type: file.type, size: file.size, data})});
  if (!response.ok) throw new Error('Upload failed: ' + file.name);
  return response.json();
}

export function openApiStorage() {
  const draftId = () => `draft:${window.RFQ_OWNER || 'anon'}`;
  return {
    readDraft: () => json(`${base()}/drafts/current`).then(r => r.ok ? r.json() : null),
    writeDraft: item => json(`${base()}/drafts/current`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({...item, attachments: (item.attachments || []).filter(a => a && !(a instanceof File))})}),
    readEntry: id => json(`${base()}/requests/${encodeURIComponent(id)}`).then(r => r.ok ? r.json() : null),
    readPreview: () => json(`${base()}/requests/preview`).then(r => r.ok ? r.json() : null),
    writePreview: item => json(`${base()}/requests/preview`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(item)}),
    listEntries: () => json(`${base()}/requests?mine=1`).then(r => r.ok ? r.json() : []),
    readSectors: () => json(`${base()}/sectors`).then(r => r.ok ? r.json() : []).then(list => (list || []).map(item => typeof item === 'string' ? item : item.name).filter(Boolean)),
    writeSectors: items => json(`${base()}/sectors`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(items)}),
    publish: async item => {
      const existing = (item.attachments || []).filter(a => a && !(a instanceof File));
      const files = (item.attachments || []).filter(a => a instanceof File);
      const uploaded = [...existing];
      for (const file of files) {
        const data = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onerror = () => reject(new Error('Could not read ' + file.name));
          reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
          reader.readAsDataURL(file);
        });
        const response = await json(`${base()}/media`, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name: file.name, type: file.type, size: file.size, data})});
        if (!response.ok) throw new Error('Upload failed: ' + file.name);
        uploaded.push(await response.json());
      }
      const record = {...item, attachments: uploaded};
      const saved = await json(`${base()}/requests`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(record)});
      if (!saved.ok) throw new Error((await saved.json().catch(() => ({}))).message || 'Publish failed');
      return saved.json();
    },
    draftId,
  };
}

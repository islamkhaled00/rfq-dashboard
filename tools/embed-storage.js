// Local prototype storage. Canonical request content and recoverable editor drafts are distinct.
const params=new URLSearchParams(location.search),recordId=params.get('record')||params.get('request')||params.get('draft')||'H104',hosted=params.get('workspace')==='request',language=params.get('lang')==='en'?'en':'ar',storageKey=hosted?recordId+':'+language:recordId,databaseName='rfq-shadcn-prototype-module-v1';
function seed(id=recordId){try{return JSON.parse(localStorage.getItem('rfq-prototype-record:'+id)||'null')}catch{return null}}
function projection(item){if(!item||params.get('audience')!=='guest')return item;const result={...item,fields:{...item.fields}};for(const key of ['company','phone','email','name'])delete result.fields[key];return result}
function workflow(item,canonical){return {...item,fields:{...item.fields,status:canonical.fields.status,publication:canonical.fields.publication,hostStatus:canonical.fields.hostStatus}}}
function coreEqual(a,b){return a.html===b.html&&JSON.stringify(a.sectors||[])===JSON.stringify(b.sectors||[])&&['title','company','phone','email','expiry','reference','delivery-location','delivery-terms'].every(key=>(a.fields?.[key]??'')===(b.fields?.[key]??''))}
function canonicalContent(canonical,local){
 const fields={...local?.fields,...canonical.fields};
 // Legacy contact/attachment data is not erased merely because a newer seed has no document snapshot.
 if(!canonical.hostHasDocument&&local?.fields)for(const key of ['phone','email','delivery-terms'])if(local.fields[key])fields[key]=local.fields[key];
 return {...local,...canonical,fields,attachments:local?.attachments??canonical.attachments??[]}
}
export async function openLocalStorage(){
 const db=await new Promise((resolve,reject)=>{const r=indexedDB.open(databaseName,1);r.onupgradeneeded=()=>{for(const n of ['drafts','entries','settings'])r.result.createObjectStore(n)};r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error)});
 window.addEventListener('pagehide',()=>db.close(),{once:true});
 function get(store,key){return new Promise((resolve,reject)=>{const tx=db.transaction(store),r=tx.objectStore(store).get(key);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error)})}
 function put(store,key,value){return new Promise((resolve,reject)=>{const tx=db.transaction(store,'readwrite');tx.objectStore(store).put(value,key);tx.oncomplete=()=>resolve(value);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)})}
 const localDraft=async()=>await get('drafts',storageKey)||(hosted?await get('drafts',recordId):null);
 const fileView=async item=>{if(!hosted||!item)return item;const shared=await get('settings','request-files:'+recordId);return Array.isArray(shared)?{...item,attachments:shared}:item};
 function writeDraft(item){if(!hosted)return put('drafts',storageKey,item);return new Promise((resolve,reject)=>{const tx=db.transaction(['drafts','settings'],'readwrite'),value={...item,hostStamp:seed()?.hostStamp};tx.objectStore('drafts').put(value,storageKey);tx.objectStore('settings').put(item.attachments||[],'request-files:'+recordId);tx.oncomplete=()=>resolve(value);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)})}

 return {mode:'local',
  readDraft:async()=>{const local=await localDraft(),canonical=seed();if(!hosted||!canonical)return fileView(local||canonical);if(!local)return fileView(canonical);if(local.hostStamp===canonical.hostStamp||coreEqual(local,canonical))return fileView(workflow(local,canonical));const choice=await new Promise(resolve=>window.dispatchEvent(new CustomEvent('rfq-draft-conflict',{detail:{resolve}})));return fileView(choice==='draft'?workflow(local,canonical):canonicalContent(canonical,local))},
  writeDraft,
  readEntry:async id=>{const local=await get('drafts',hosted?String(id)+':'+language:String(id))||await get('drafts',String(id))||await get('entries',String(id)),canonical=seed(String(id));return projection(await fileView(hosted&&canonical?canonicalContent(canonical,local):local||canonical))},
  readPreview:async()=>projection(await fileView(await get('settings','preview:'+storageKey)||await localDraft()||seed())),
  writePreview:item=>put('settings','preview:'+storageKey,item),
  listEntries:async()=>{const item=await get('entries',storageKey);return item?[item]:[]},
  readSectors:async()=>{const saved=await get('settings','sectors'),known=Array.isArray(saved)?saved:['الصناعات الهندسية','التعبئة والتغليف','الصناعات الغذائية','الكيماويات الصناعية','الصناعة والتصنيع'];return [...new Set([...known,...(seed()?.sectors||[])])]},writeSectors:items=>put('settings','sectors',items),
  publish:async item=>{const record={...item,id:recordId,updatedAt:Date.now()};await put('entries',storageKey,record);await put('drafts',storageKey,record);if(window.parent!==window)window.parent.postMessage({type:'rfq-prototype-saved',id:recordId,record},location.origin);return record}
 };
}

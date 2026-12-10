// Read-only source probes; outputs are confined to qa/full-review.
const fs = require('fs'), path = require('path'), ts = require('typescript'), vm = require('vm');
const root = process.cwd();
const cache = new Map();
function load(rel) {
 const file = path.resolve(root, rel); if(cache.has(file)) return cache.get(file).exports;
 const module = {exports:{}}; cache.set(file,module);
 const source = fs.readFileSync(file,'utf8');
 const js = ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
 const customRequire = name => name.startsWith('.') ? load(path.relative(root,path.resolve(path.dirname(file),name))+'.ts') : require(name);
 new Function('require','module','exports',js)(customRequire,module,module.exports); return module.exports;
}
(async()=>{
 const model=load('src/features/rfq/model.ts'), lifecycle=load('src/features/rfq/request-lifecycle.ts');
 const results=[];
 const record=structuredClone(model.fixtures[0]); record.status='draft'; record.activity=Array.from({length:2000},()=>({ar:'x',en:'x'}));
 lifecycle.parseStoredRecords(JSON.stringify([record]));
 const transition=model.transitionRequest(record,'submit','manager'); let reloadRejected=false;
 try { lifecycle.parseStoredRecords(JSON.stringify([transition.record])); } catch { reloadRejected=true; }
 results.push({id:'DI-01',probe:'Actual transitionRequest at maximum valid activity',transitionOk:transition.ok,activityLength:transition.record.activity.length,reloadRejected});
 const draft=structuredClone(model.fixtures[0]); draft.status='draft'; const projected=model.exportRecord(draft);
 results.push({id:'DI-02',probe:'Actual exportRecord workflow projection',canonicalStatus:draft.status,projectedPublication:projected.fields.publication,projectedStatus:projected.fields.status});
 const code=fs.readFileSync('src/features/rfq/index.tsx','utf8'); const start=code.indexOf('  const moduleSaved = useCallback('), end=code.indexOf('\n  function newDraft()',start);
 const callbackCode=ts.transpileModule(code.slice(start,end)+'\nglobalThis.callback = moduleSaved;', {compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText;
 let current=[structuredClone(model.fixtures[0])]; const sandbox={useCallback:fn=>fn,setRecords:fn=>{current=fn(current)},setNotice:()=>{}};
 vm.runInNewContext(callbackCode,sandbox); const oldEnglish=current[0].title.en;
 sandbox.callback(current[0].id,'AR replacement','<p>new body</p>');
 results.push({id:'DI-03',probe:'Actual extracted moduleSaved callback',englishWasDistinct:oldEnglish!=='AR replacement',englishOverwritten:current[0].title.en==='AR replacement',descriptionUnchanged:current[0].description.ar===model.fixtures[0].description.ar});
 const storageCode=fs.readFileSync('public/rfq-module/assets/storage.js','utf8');
 const readEntry=storageCode.match(/readEntry:async id=>projection\(([^\n]+)\),/)[1];
 const value=await new Function('get','seed','id','return (async()=>('+readEntry+'))()')(async(store)=>store==='drafts'?{fields:{title:'stale'}}:undefined,()=>({fields:{title:'new seed'}}),'H104');
 results.push({id:'DI-02',probe:'Actual storage readEntry precedence expression',selectedTitle:value.fields.title});
 const exports=load('src/features/rfq/reports/exports.ts'), query=load('src/features/rfq/reports/query.ts');
 const r=structuredClone(model.fixtures[0]);r.title={ar:'=SUM(1,2)',en:'=SUM(1,2)'};
 const row=query.toReportRows([r],new Date('2026-12-08T00:00:00Z'))[0];
 const bytes=await exports.makeWorkbook([row],{lang:'en',source:'security probe',asOf:'2026-12-08T00:00:00Z',timezone:'UTC',filters:'none'});
 const ExcelJS=require('exceljs'), book=new ExcelJS.Workbook();await book.xlsx.load(bytes);
 const cell=book.worksheets[0].getCell('C8');
 results.push({id:'SEC-EXPORT',probe:'Real makeWorkbook XLSX roundtrip',value:cell.value,type:cell.type,formula:cell.formula??null});
 fs.writeFileSync('qa/full-review/security-probe-results.json',JSON.stringify(results,null,2));console.log(JSON.stringify(results,null,2));
})().catch(e=>{console.error(e.stack);process.exitCode=1});

import fs from 'node:fs'
import path from 'node:path'
import {createHash} from 'node:crypto'
import {compile} from 'tailwindcss'
const root=path.resolve(import.meta.dirname,'..')
const folder=path.join(root,'public/rfq-module')
const assets=path.join(folder,'assets')
const source=['preview.html',...fs.readdirSync(assets).filter(n=>n.endsWith('.js')).map(n=>'assets/'+n)].map(n=>fs.readFileSync(path.join(folder,n),'utf8')).join('\n')
const candidates=[...new Set(source.match(/[^\s"'`<>]+/g)||[])]
const theme=fs.readFileSync(path.join(root,'node_modules/tailwindcss/theme.css'),'utf8')
const preflight=fs.readFileSync(path.join(root,'node_modules/tailwindcss/preflight.css'),'utf8')
const css=theme+'\n'+preflight+`\n@theme { --color-brand:#102b4e;--color-brand-50:#edf3f8;--color-brand-100:#d7e3ef;--color-brand-500:#102b4e;--color-brand-600:#1b416d;--color-brand-700:#102b4e;--font-sans:Tahoma,Arial,sans-serif;--font-mono:monospace; }\n@tailwind utilities;`
const compiler=await compile(css)
const output=compiler.build(candidates)+'\ninput:not([type=checkbox]),textarea,select{border-width:1px;padding:.5rem .75rem;background:transparent}input[type=checkbox]{appearance:auto}button,a{cursor:pointer}'
fs.writeFileSync(path.join(assets,'preview-utilities.css'),output)
const manifestPath=path.join(root,'embed-source-manifest.json')
const manifest=JSON.parse(fs.readFileSync(manifestPath,'utf8'))
manifest.files['assets/preview-utilities.css']=createHash('sha256').update(output).digest('hex')
fs.writeFileSync(manifestPath,JSON.stringify(manifest,null,2))
console.log('Compiled offline utility CSS:',output.length,'bytes')

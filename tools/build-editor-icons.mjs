// Export only installed Lucide SVGs; no runtime CDN or package download.
import fs from 'node:fs/promises';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import * as icons from 'lucide-react';
const names={
 'legacy-bold':'Bold','legacy-italic':'Italic','legacy-underline':'Underline','legacy-heading':'Heading2','legacy-paragraph':'Pilcrow',
 'legacy-list':'List','legacy-ordered':'ListOrdered','legacy-link':'Link','legacy-image':'Image','legacy-table':'Table2','legacy-clear':'RemoveFormatting',
 'rfq-tool-undo':'Undo2','rfq-tool-redo':'Redo2','rfq-more-tools':'Ellipsis',
 'rfq-tool-strike':'Strikethrough','rfq-tool-sup':'Superscript','rfq-tool-sub':'Subscript',
 'rfq-tool-align-left':'AlignLeft','rfq-tool-align-center':'AlignCenter','rfq-tool-align-right':'AlignRight','rfq-tool-justify':'AlignJustify',
 'rfq-tool-rtl':'PilcrowRight','rfq-tool-ltr':'PilcrowLeft','rfq-tool-indent':'IndentIncrease','rfq-tool-outdent':'IndentDecrease',
 'rfq-tool-code':'CodeXml','rfq-tool-pre':'SquareCode','rfq-tool-hr':'Minus',
 'rfq-tool-focus':'Maximize2','rfq-tool-focus-exit':'Minimize2',
 'rfq-menu-edit':'SquarePen','rfq-menu-insert':'CirclePlus','rfq-menu-format':'Type','rfq-menu-table':'Table2'
};
const result={};
for(const [id,name] of Object.entries(names)){
 if(!icons[name])throw new Error('Installed Lucide icon unavailable: '+name);
 result[id]=renderToStaticMarkup(createElement(icons[name],{size:18,strokeWidth:1.8,'aria-hidden':'true',focusable:'false'}));
}
await fs.writeFile('tools/editor-icons.json',JSON.stringify(result,null,2)+'\n');
console.log('Exported '+Object.keys(result).length+' local Lucide icons');

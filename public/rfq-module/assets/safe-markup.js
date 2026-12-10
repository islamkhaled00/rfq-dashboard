// Shared editor/preview allowlist. Returns an inert template, never live HTML.
const tags = new Set('p div br h2 h3 h4 b strong i em u s strike sup sub ul ol li blockquote a table thead tbody tfoot tr th td caption hr pre code span img'.split(' '));
const discard = new Set('script style iframe template object embed noscript svg math'.split(' '));
const directionBlocks = new Set('p div h2 h3 h4 li ul ol blockquote th td caption pre table'.split(' '));
const maxHtml = 60000;
function safeLink(value) {
  try { const url = new URL(String(value).trim()); return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : null; } catch { return null; }
}
function cleanMarkup(html) {
  const input = document.createElement('template'), output = document.createElement('template');
  // Drop a cut-off final tag rather than accepting a corrupted image attribute.
  let text=String(html); if(text.length>maxHtml){text=text.slice(0,maxHtml);if(text.lastIndexOf('<')>text.lastIndexOf('>'))text=text.slice(0,text.lastIndexOf('<'));}
  input.innerHTML=text;
  function number(node,target,name,min,max){const raw=node.getAttribute(name);if(raw!==null&&/^\d+$/.test(raw)&&Number(raw)>=min&&Number(raw)<=max)target.setAttribute(name,raw);}
  function copy(node,parent,depth){
    if(depth>40)return;
    if(node.nodeType===Node.TEXT_NODE){parent.append(document.createTextNode(node.data));return;}
    if(node.nodeType!==Node.ELEMENT_NODE||node.namespaceURI!=='http://www.w3.org/1999/xhtml'||discard.has(node.localName))return;
    const tag=node.localName;let target=parent;
    if(tags.has(tag)){
      target=document.createElement(tag);
      const dir=node.getAttribute('dir');if(['rtl','ltr','auto'].includes(dir))target.dir=dir;else if(directionBlocks.has(tag))target.dir='auto';
      if(tag==='img'){
        const src=node.getAttribute('src')||'';
        if(!/^data:image\/(png|jpe?g|webp|gif);base64,[a-z0-9+/]+={0,2}$/i.test(src))return;
        target.src=src;target.alt=(node.getAttribute('alt')||'').slice(0,200);target.loading='lazy';
        number(node,target,'width',1,320);number(node,target,'height',1,220);
        if(target.hasAttribute('width'))target.style.width=target.getAttribute('width')+'px';
        if(target.hasAttribute('height'))target.style.height=target.getAttribute('height')+'px';
      }
      if(tag==='a'){const href=safeLink(node.getAttribute('href')||'');if(href){target.href=href;target.target='_blank';target.rel='noopener noreferrer';}}
      if(['td','th'].includes(tag)){number(node,target,'rowspan',1,12);number(node,target,'colspan',1,12);const scope=node.getAttribute('scope');if(['col','row'].includes(scope))target.setAttribute('scope',scope);}
      if(tag==='table'){number(node,target,'border',0,8);number(node,target,'cellpadding',0,24);number(node,target,'cellspacing',0,12);}
      const style=node.style;
      if(/^(left|center|right|justify|start|end)$/.test(style.textAlign))target.style.textAlign=style.textAlign;
      if(['td','th'].includes(tag)&&/^(top|middle|bottom|baseline)$/.test(style.verticalAlign))target.style.verticalAlign=style.verticalAlign;
      if(directionBlocks.has(tag)&&/^(?:\d+(?:\.\d+)?)(px|em)$/.test(style.marginInlineStart)){
        const n=parseFloat(style.marginInlineStart),unit=style.marginInlineStart.endsWith('em')?'em':'px';if(n<=(unit==='em'?12:192))target.style.marginInlineStart=n+unit;
      }
      if(tag==='table'&&/^(?:\d+(?:\.\d+)?)(%|px)$/.test(style.width)){
        const n=parseFloat(style.width),unit=style.width.endsWith('%')?'%':'px';if(n>=1&&n<=(unit==='%'?100:1200))target.style.width=n+unit;
      }
      parent.append(target);
    }
    for(const child of node.childNodes)copy(child,target,depth+1);
  }
  for(const node of input.content.childNodes)copy(node,output.content,0);
  return output;
}
export {cleanMarkup,safeLink,directionBlocks};

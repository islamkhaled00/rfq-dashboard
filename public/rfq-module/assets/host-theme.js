// Mirror the owning prototype's theme only; standalone page controls still work.
(() => {
  if (window.parent === window) return;
  try {
    const parentRoot=window.parent.document.documentElement;
    document.documentElement.dataset.embedded='true';
    const apply=()=>{document.documentElement.dataset.theme=(parentRoot.dataset.theme==='dark' || (!parentRoot.dataset.theme && parentRoot.classList.contains('dark')))?'dark':'light';};
    apply();
    const observer=new MutationObserver(apply); observer.observe(parentRoot,{attributes:true,attributeFilter:['class','data-theme']});
    addEventListener('pagehide',()=>observer.disconnect(),{once:true});
  } catch { /* Cross-origin embedding is outside the local prototype. */ }
})();

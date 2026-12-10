(() => {
  const root = document.documentElement;
  const key = 'stitch-rfq-appearance';
  const system = matchMedia('(prefers-color-scheme: dark)');
  const trigger = document.querySelector('#theme-toggle');
  const menu = document.querySelector('#themeDropdown');
  const details = document.querySelector('#theme-picker');
  const buttons = [...document.querySelectorAll('[data-theme-choice]')];
  let choice;
  try { choice = localStorage.getItem(key); } catch {}
  if (!['light','dark','system'].includes(choice)) choice = 'dark';
  function apply() {
    const dark = choice === 'dark' || (choice === 'system' && system.matches);
    root.dataset.theme = dark ? 'dark' : 'light';
    for (const button of buttons) button.setAttribute('aria-pressed', String(button.dataset.themeChoice === choice));
  }
  function close() {
    if (details) details.open = false;
    if (menu) { menu.hidden = true; trigger.setAttribute('aria-expanded','false'); }
  }
  if (menu) {
    close();
    menu.classList.remove('hidden');
    trigger.addEventListener('click', () => {
      if (!menu.hidden) return close();
      menu.hidden = false; trigger.setAttribute('aria-expanded','true');
    });
  }
  for (const button of buttons) button.addEventListener('click', () => {
    choice = button.dataset.themeChoice;
    try { localStorage.setItem(key,choice); } catch {}
    apply(); close(); trigger.focus();
  });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && (details?.open || (menu && !menu.hidden))) { close(); trigger.focus(); } });
  document.addEventListener('click', event => { if (!(details || trigger.parentElement).contains(event.target)) close(); });
  system.addEventListener('change', apply);
  addEventListener('storage', event => { if (event.key === key) { choice = ['light','dark','system'].includes(event.newValue) ? event.newValue : 'dark'; apply(); } });
  apply();
})();

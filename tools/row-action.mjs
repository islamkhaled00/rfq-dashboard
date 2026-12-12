// Open a row's contextual menu, then activate one action. Beta.1.1 moved the secondary row
// actions (edit/archive/restore/delete) into an accessible menu; the visible preview action
// keeps its own test id. Legacy checks call this helper instead of clicking a hidden button.
export async function rowAction(page, id, name) {
  await openRowMenu(page, id)
  await page.getByTestId(`row-${name}-${id}`).click()
}

export async function openRowMenu(page, id) {
  const trigger = page.getByTestId(`row-menu-${id}`)
  const menu = page.getByRole('menu')
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click()
  }
  try {
    await menu.waitFor({ state: 'visible', timeout: 2500 })
  } catch {
    // a re-render can close the menu right after the click; retry once from scratch
    await trigger.click()
    await menu.waitFor({ state: 'visible', timeout: 5000 })
  }
}

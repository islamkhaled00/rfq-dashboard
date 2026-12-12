// Open a row's contextual menu, then activate one action. Beta.1.1 moved the secondary row
// actions (edit/archive/restore/delete) into an accessible menu; the visible preview action
// keeps its own test id. Legacy checks call this helper instead of clicking a hidden button.
export async function rowAction(page, id, name) {
  await openRowMenu(page, id)
  await page.getByTestId(`row-${name}-${id}`).click()
}

export async function openRowMenu(page, id) {
  const trigger = page.getByTestId(`row-menu-${id}`)
  // clicking an already-open trigger would close the menu and hide the item mid-action
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click()
  }
  // Radix mounts the content in a portal; wait for it before clicking an item
  await page.getByRole('menu').waitFor({ state: 'visible' })
}

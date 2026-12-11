import { describe, expect, it, vi } from 'vitest'
import { render } from 'vitest-browser-react'
import { userEvent } from 'vitest/browser'
import { Files } from 'lucide-react'
import { NeumorphicKpiCard } from './kpi-card'

describe('NeumorphicKpiCard', () => {
  it('renders the real value with its locale, label and note', async () => {
    const screen = await render(
      <NeumorphicKpiCard
        label='All requests'
        value={1234}
        note='In the synthetic fixture set'
        locale='en-US'
        testId='kpi-all'
      />
    )
    await expect.element(screen.getByText('1,234')).toBeInTheDocument()
    await expect.element(screen.getByText('All requests')).toBeInTheDocument()
    await expect
      .element(screen.getByText('In the synthetic fixture set'))
      .toBeInTheDocument()
  })

  it('formats Arabic-Indic digits when the locale is ar-EG', async () => {
    const screen = await render(
      <NeumorphicKpiCard label='إجمالي الطلبات' value={1234} locale='ar-EG' />
    )
    const text = screen.getByText(/[١٢٣٤]/)
    await expect.element(text).toBeInTheDocument()
    expect(document.querySelector('.nm-kpi')?.textContent).not.toContain('1,234')
  })

  it('shows an explicit empty state instead of inventing a zero', async () => {
    const screen = await render(
      <NeumorphicKpiCard
        label='Review queue'
        value={null}
        emptyLabel='No data yet'
        testId='kpi-empty'
      />
    )
    await expect.element(screen.getByText('—')).toBeInTheDocument()
    expect(document.querySelector('.nm-kpi.is-empty')).not.toBeNull()
    expect(document.querySelector('.nm-kpi')?.textContent).not.toContain('0')
  })

  it('renders a loading skeleton and reports aria-busy', async () => {
    await render(
      <NeumorphicKpiCard label='Loading' value={0} loading testId='kpi-loading' />
    )
    const root = document.querySelector('.nm-kpi') as HTMLElement
    expect(root.getAttribute('aria-busy')).toBe('true')
    expect(root.querySelector('.nm-kpi__skeleton')).not.toBeNull()
    expect(document.querySelector('.nm-kpi')?.textContent).not.toContain('0')
  })

  it('is a real button when it navigates, and a static card otherwise', async () => {
    const onClick = vi.fn()
    const action = await render(
      <NeumorphicKpiCard
        label='All requests'
        value={3}
        icon={<Files />}
        onClick={onClick}
      />
    )
    const button = action.getByRole('button', { name: 'All requests: 3' })
    await expect.element(button).toBeInTheDocument()
    await userEvent.click(button)
    expect(onClick).toHaveBeenCalledTimes(1)

    const staticCard = await render(<NeumorphicKpiCard label='Static' value={3} />)
    const staticText = staticCard.getByText('Static')
    expect(staticText.element().closest('.nm-kpi')?.tagName).toBe('DIV')
  })
})

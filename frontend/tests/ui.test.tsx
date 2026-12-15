import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { FilterTabs, human, Modal } from '../src/ui'

describe('deadline display', () => {
  it('preserves date-only precision and local clock time', () => {
    expect(human('2026-12-22')).toBe('22 Dec 2026')
    expect(human('2026-12-22T15:30:00')).toBe('22 Dec 2026, 3:30 PM')
    expect(human('2026-12-22T15:30:00+05:30')).toBe('22 Dec 2026, 3:30 PM +05:30')
  })
  it('keeps unfamiliar formats visible', () => {
    expect(human('22 December, 15:30')).toBe('22 December, 15:30')
  })
})

it('exposes the selected filter through the button accessible state', () => {
  const onChange = vi.fn()
  render(<FilterTabs options={{all: 'All', conflict: 'Conflicts'}} value="all" onChange={onChange} />)
  expect(screen.getByRole('button', {name: 'All'})).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByRole('button', {name: 'Conflicts'}))
  expect(onChange).toHaveBeenCalledWith('conflict')
})

it('gives confirmation dialogs an accessible name and a dismissal control', () => {
  function Example() {
    const [open, setOpen] = useState(true)
    return <Modal title="Apply amendment" description="Review the revised deadline." open={open} onOpenChange={setOpen}><button>Confirm</button></Modal>
  }
  render(<Example />)
  expect(screen.getByRole('dialog', {name: 'Apply amendment'})).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: 'Close dialog'}))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

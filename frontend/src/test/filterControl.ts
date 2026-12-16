import { fireEvent, screen, within } from '@testing-library/react'

// On desktop the rail shows five quick chips (All, HDB, Has lots, EV, Malls)
// and keeps every filter, the radius included, behind its Filters button in a
// dialog. Open that dialog once, then find the control a test names inside it.
export function filterControl(role: 'button' | 'radio', name: RegExp | string): HTMLElement {
  let dialog = document.querySelector<HTMLDialogElement>('dialog[open]')
  if (!dialog) {
    fireEvent.click(screen.getByRole('button', { name: /^filters/i }))
    dialog = document.querySelector<HTMLDialogElement>('dialog[open]')
  }
  if (!dialog) throw new Error('the Filters dialog did not open')
  return within(dialog).getByRole(role, { name })
}

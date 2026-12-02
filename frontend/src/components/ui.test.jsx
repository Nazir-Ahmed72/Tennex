import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ProgressBar, RoleBadge, StatusBadge } from './ui'

describe('badges and progress', () => {
  it('shows status and role as words', () => {
    render(<><StatusBadge status="failed" /><RoleBadge role="coach" /></>)
    expect(screen.getByText('Failed')).toBeInTheDocument()
    expect(screen.getByText('Coach')).toBeInTheDocument()
  })
  it('exposes progress to screen readers', () => {
    render(<ProgressBar value={0.42} label="Overall progress" />)
    expect(screen.getByRole('progressbar', { name: 'Overall progress' })).toHaveAttribute('aria-valuenow', '42')
    expect(screen.getByText('42%')).toBeInTheDocument()
  })
})

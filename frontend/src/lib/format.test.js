import { describe, expect, it } from 'vitest'
import { checkVideoFile, formatBytes, formatDuration, landingPage, navItems, percent, roleLabel, roundLabel, stageStates, statusInfo, todayIso } from './format'

describe('stageStates', () => {
  it('marks stages before the current one done', () => {
    expect(stageStates('court', 'processing')).toEqual(['done', 'done', 'current', 'pending', 'pending', 'pending', 'pending'])
  })
  it('shows nothing done while the video is still on its way to Colab', () => {
    expect(stageStates('colab_waiting', 'processing').every((s) => s === 'pending')).toBe(true)
  })
  it('shows everything done once Colab has finished or the match is completed', () => {
    expect(stageStates('colab_receiving', 'processing').every((s) => s === 'done')).toBe(true)
    expect(stageStates(null, 'completed').every((s) => s === 'done')).toBe(true)
  })
})

describe('labels are text, never only colour (USE-2)', () => {
  it('names every match status and role', () => {
    for (const s of ['registered', 'queued', 'processing', 'completed', 'failed']) expect(statusInfo(s).label).toMatch(/\w/)
    expect(roleLabel('admin')).toBe('Administrator')
    expect(statusInfo('weird').label).toBe('weird')
  })
})

describe('checkVideoFile (FR6.1, SEC-10)', () => {
  const file = (name, size) => ({ name, size })
  it('accepts an MP4 up to 4 GB', () => expect(checkVideoFile(file('Match.MP4', 10))).toBeNull())
  it('refuses other formats, empty and huge files', () => {
    expect(checkVideoFile(null)).toMatch(/Choose/)
    expect(checkVideoFile(file('a.avi', 10))).toMatch(/MP4/)
    expect(checkVideoFile(file('a.mp4', 0))).toMatch(/empty/)
    expect(checkVideoFile(file('a.mp4', 5 * 1024 ** 3))).toMatch(/4 GB/)
  })
})

describe('formatters', () => {
  it('formats sizes, durations and percentages', () => {
    expect(formatBytes(43816278)).toBe('41.8 MB')
    expect(formatDuration(244.1)).toBe('4:04')
    expect(percent(0.456)).toBe('46%')
    expect(percent(2)).toBe('100%')
  })
})

describe('landingPage after sign-in', () => {
  it('never sends a non-admin to the admin pages', () => {
    for (const role of ['general', 'coach', 'broadcaster', 'organizer']) {
      expect(landingPage('/admin/users', role)).toBe('/matches')
    }
    expect(landingPage('/admin/users', 'admin')).toBe('/admin/users')
  })
  it('returns to an ordinary page after an expired session', () => {
    expect(landingPage('/matches/5', 'coach')).toBe('/matches/5')
  })
  it('goes to my matches when nothing was remembered', () => {
    expect(landingPage(undefined, 'general')).toBe('/matches')
    expect(landingPage('/signin', 'admin')).toBe('/matches')
  })
})

describe('top bar per role (SRS UI-2)', () => {
  const labels = (role) => navItems(role).map((i) => i.label)
  it('viewers only see public matches', () => {
    expect(labels(undefined)).toEqual(['Public Matches'])
  })
  it('general user, coach and broadcaster get the same pages (SRS Table 2.2)', () => {
    const general = labels('general')
    expect(general).toEqual(['My Matches', 'Public Matches', 'Upload Match'])
    expect(labels('coach')).toEqual(general)
    expect(labels('broadcaster')).toEqual(general)
  })
  it('organizers add Tournaments, administrators their three screens', () => {
    expect(labels('organizer')).toEqual(['My Matches', 'Public Matches', 'Upload Match', 'Tournaments'])
    expect(labels('admin')).toEqual(['My Matches', 'Public Matches', 'Upload Match', 'All Matches', 'Users & Approvals', 'Publish'])
  })
  it('a remembered organizer page is only reused by an organizer', () => {
    expect(landingPage('/tournaments', 'coach')).toBe('/matches')
    expect(landingPage('/tournaments', 'organizer')).toBe('/tournaments')
  })
  it('rounds and today are formatted for the forms', () => {
    expect(roundLabel('qf')).toBe('Quarter-final')
    expect(todayIso(new Date(2026, 0, 5))).toBe('2026-01-05')
  })
})

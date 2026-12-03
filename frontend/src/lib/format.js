// Labels and small formatters. Every status, stage and role is shown as text, not only colour (USE-2).

export const MATCH_STATUS = {
  registered: { label: 'Received', tone: 'slate' },
  queued: { label: 'Queued', tone: 'amber' },
  processing: { label: 'Processing', tone: 'blue' },
  completed: { label: 'Completed', tone: 'green' },
  failed: { label: 'Failed', tone: 'red' },
}

export function statusInfo(status) {
  return MATCH_STATUS[status] || { label: status || 'Unknown', tone: 'slate' }
}

// The pipeline stages in order (backend/app/pipeline/orchestrator.py STAGE_ORDER).
export const STAGES = [
  { key: 'frames', label: 'Reading the video' },
  { key: 'ball', label: 'Tracking the ball' },
  { key: 'court', label: 'Finding the court' },
  { key: 'players', label: 'Tracking the players' },
  { key: 'play', label: 'Separating play from breaks' },
  { key: 'bounce_rules', label: 'Checking bounces' },
  { key: 'events', label: 'Detecting events' },
]

// Colab stages (backend/app/runners/colab.py) happen before and after the pipeline stages.
const BEFORE = ['colab_sending', 'colab_waiting']
const AFTER = ['colab_receiving', 'imported']

// For each pipeline stage: 'done', 'current' or 'pending', given the job's current stage.
export function stageStates(currentStage, matchStatus) {
  if (matchStatus === 'completed') return STAGES.map(() => 'done')
  if (AFTER.includes(currentStage)) return STAGES.map(() => 'done')
  const index = STAGES.findIndex((s) => s.key === currentStage)
  if (index < 0 || BEFORE.includes(currentStage)) return STAGES.map(() => 'pending')
  return STAGES.map((_, i) => (i < index ? 'done' : i === index ? 'current' : 'pending'))
}

export const ROLES = {
  admin: 'Administrator',
  coach: 'Coach',
  broadcaster: 'Broadcaster',
  organizer: 'Organizer',
  general: 'General user',
}

export function roleLabel(role) {
  return ROLES[role] || role
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return ''
  const units = ['B', 'KB', 'MB', 'GB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}

export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

export function formatDate(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString()
}

export function percent(fraction) {
  const value = Math.max(0, Math.min(1, Number(fraction) || 0))
  return `${Math.round(value * 100)}%`
}

// Upload limits checked in the browser before sending (the server checks again; SEC-10, FR6.1).
export const MAX_UPLOAD_BYTES = 4 * 1024 ** 3

export function checkVideoFile(file) {
  if (!file) return 'Choose a video file'
  if (!file.name.toLowerCase().endsWith('.mp4')) return 'Only MP4 videos can be uploaded'
  if (file.size > MAX_UPLOAD_BYTES) return 'The video is larger than 4 GB'
  if (file.size === 0) return 'The file is empty'
  return null
}

// Where to go after signing in. A page remembered from before (e.g. after the session expired) is
// used only if this user may open it: the Approvals page is for administrators, so anyone else
// goes to their matches (otherwise a user signing in after an admin landed on "no permission").
export const HOME_PAGE = '/matches'
const ADMIN_PAGES = ['/admin']
const ORGANIZER_PAGES = ['/tournaments']

export function landingPage(from, role) {
  if (!from || from === '/signin' || from === '/signup' || from === '/pending') return HOME_PAGE
  if (ADMIN_PAGES.some((p) => from.startsWith(p)) && role !== 'admin') return HOME_PAGE
  if (ORGANIZER_PAGES.some((p) => from.startsWith(p)) && role !== 'organizer') return HOME_PAGE
  return from
}

// Tournament rounds (FR6.3), in tournament order.
export const ROUNDS = [
  { value: 'r32', label: 'Round of 32' },
  { value: 'r16', label: 'Round of 16' },
  { value: 'qf', label: 'Quarter-final' },
  { value: 'sf', label: 'Semi-final' },
  { value: 'final', label: 'Final' },
  { value: 'other', label: 'Other' },
]

export function roundLabel(value) {
  return ROUNDS.find((r) => r.value === value)?.label || ''
}

// Visibility badge (UI-3), the administrator's publish states (FR15.2) and account states, as text.
export const VISIBILITY = {
  private: { label: 'Private', tone: 'slate' },
  public: { label: 'Public', tone: 'violet' },
}

export const PUBLISH_STATE = {
  processing: { label: 'Processing', tone: 'blue' },
  ready: { label: 'Ready, not published', tone: 'amber' },
  published: { label: 'Published', tone: 'green' },
  failed: { label: 'Failed', tone: 'red' },
}

export const USER_STATUS = {
  pending: { label: 'Pending', tone: 'amber' },
  active: { label: 'Active', tone: 'green' },
  rejected: { label: 'Rejected', tone: 'red' },
  deactivated: { label: 'Deactivated', tone: 'slate' },
}

// Top bar per role (SRS UI-2). General user, coach and broadcaster are the same (Table 2.2).
export function navItems(role) {
  if (!role) return [{ to: '/public', label: 'Public Matches' }]
  const items = [
    { to: '/matches', label: 'My Matches' },
    { to: '/public', label: 'Public Matches' },
    { to: '/upload', label: 'Upload Match' },
  ]
  if (role === 'organizer') items.push({ to: '/tournaments', label: 'Tournaments' })
  if (role === 'admin') {
    items.push({ to: '/admin/matches', label: 'All Matches' })
    items.push({ to: '/admin/users', label: 'Users & Approvals' })
    items.push({ to: '/admin/publish', label: 'Publish' })
  }
  return items
}

// Today as YYYY-MM-DD in local time, for the "no future match date" limit (FR6.4).
export function todayIso(now = new Date()) {
  const pad = (n) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

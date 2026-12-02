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

export function landingPage(from, role) {
  if (!from || from === '/signin' || from === '/signup' || from === '/pending') return HOME_PAGE
  if (ADMIN_PAGES.some((p) => from.startsWith(p)) && role !== 'admin') return HOME_PAGE
  return from
}

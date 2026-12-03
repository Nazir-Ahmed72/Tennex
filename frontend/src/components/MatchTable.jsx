// The match list used by My Matches, All Matches and the Tournaments screen, with its search and
// filter bar (FR5.1-FR5.3, FR6.8, FR13.3, FR13.4). Each row shows status, visibility and, while
// queued, the place in the processing queue, all as text (USE-2).
import { Link } from 'react-router-dom'
import { formatDate, formatDuration, MATCH_STATUS, percent, ROUNDS, roundLabel, VISIBILITY } from '../lib/format'
import { Badge, StatusBadge } from './ui'

export function MatchFilters({ filters, onChange, showRound = false, showOrder = true }) {
  const set = (key) => (e) => onChange({ ...filters, [key]: e.target.value })
  return (
    <div className="flex flex-wrap items-end gap-3">
      <div className="min-w-[14rem] flex-1">
        <label className="label" htmlFor="q">Search by player</label>
        <input id="q" type="search" className="input" placeholder="Player or title" value={filters.q || ''} onChange={set('q')} />
      </div>
      <div>
        <label className="label" htmlFor="status">Status</label>
        <select id="status" className="input" value={filters.status || ''} onChange={set('status')}>
          <option value="">All</option>
          {['queued', 'processing', 'completed', 'failed'].map((s) => (
            <option key={s} value={s}>{MATCH_STATUS[s].label}</option>
          ))}
        </select>
      </div>
      {showRound && (
        <div>
          <label className="label" htmlFor="round">Round</label>
          <select id="round" className="input" value={filters.round || ''} onChange={set('round')}>
            <option value="">All rounds</option>
            {ROUNDS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </div>
      )}
      {showOrder && (
        <div>
          <label className="label" htmlFor="order">Sort</label>
          <select id="order" className="input" value={filters.order || 'newest'} onChange={set('order')}>
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
          </select>
        </div>
      )}
    </div>
  )
}

function StatusCell({ match }) {
  return (
    <div className="flex flex-col items-start gap-1">
      <StatusBadge status={match.status} />
      {match.queue_position && <span className="text-xs text-slate-600">Queue position {match.queue_position}</span>}
      {match.status === 'processing' && <span className="text-xs text-blue-800">{percent(match.progress)}</span>}
    </div>
  )
}

export function MatchTable({ matches, showOwner = false, showRound = false, empty = 'No matches found.' }) {
  if (!matches.length) return <p className="text-slate-600">{empty}</p>
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
      <table className="min-w-full text-left text-sm">
        <thead className="bg-slate-50 text-slate-600">
          <tr>
            <th className="px-4 py-3 font-medium">Match</th>
            {showRound && <th className="px-4 py-3 font-medium">Round</th>}
            {showOwner && <th className="px-4 py-3 font-medium">Uploaded by</th>}
            <th className="px-4 py-3 font-medium">Uploaded</th>
            <th className="px-4 py-3 font-medium">Duration</th>
            <th className="px-4 py-3 font-medium">Status</th>
            <th className="px-4 py-3 font-medium">Visibility</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {matches.map((m) => (
            <tr key={m.id} className="hover:bg-slate-50">
              <td className="px-4 py-3">
                <Link to={`/matches/${m.id}`} className="font-medium text-emerald-800 hover:underline">{m.title}</Link>
                <div className="text-xs text-slate-500">
                  {m.player1_name} vs {m.player2_name}
                  {!showRound && m.tournament_name ? ` · ${m.tournament_name}${m.round ? `, ${roundLabel(m.round)}` : ''}` : ''}
                </div>
              </td>
              {showRound && <td className="px-4 py-3">{roundLabel(m.round) || '—'}</td>}
              {showOwner && <td className="px-4 py-3">{m.owner_username || '—'}</td>}
              <td className="px-4 py-3 text-slate-600">{formatDate(m.created_at)}</td>
              <td className="px-4 py-3 text-slate-600">{m.duration_s ? formatDuration(m.duration_s) : '—'}</td>
              <td className="px-4 py-3"><StatusCell match={m} /></td>
              <td className="px-4 py-3">
                <Badge tone={VISIBILITY[m.visibility]?.tone}>{VISIBILITY[m.visibility]?.label || m.visibility}</Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

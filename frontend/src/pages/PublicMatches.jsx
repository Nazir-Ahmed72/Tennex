// Watch Public Matches (M3; FR3.1-FR3.5): the matches administrators published, for anyone, without
// signing in. Search by player, newest or oldest first, and an invitation to analyse your own (FR3.4).
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { publicMatches } from '../api/endpoints'
import { useAuth } from '../auth/AuthContext'
import { Alert, Spinner } from '../components/ui'
import { formatDate, formatDuration } from '../lib/format'
import { usePolling } from '../lib/usePolling'

export default function PublicMatches() {
  const { user } = useAuth()
  const [filters, setFilters] = useState({ q: '', order: 'newest' })
  const { data, error } = usePolling(() => publicMatches.list(filters), [filters.q, filters.order], 30000)
  const set = (key) => (e) => setFilters({ ...filters, [key]: e.target.value })

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Public matches</h1>
        <p className="text-sm text-slate-600">Matches published by the Tennex team, analysed from broadcast video.</p>
      </div>
      {!user && (
        <Alert tone="blue">
          Want your own match analysed? <Link to="/signup" className="font-medium underline">Create an account</Link> or{' '}
          <Link to="/signin" className="font-medium underline">sign in</Link> to upload a video.
        </Alert>
      )}
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[14rem] flex-1">
          <label className="label" htmlFor="pubq">Search by player</label>
          <input id="pubq" type="search" className="input" value={filters.q} onChange={set('q')} />
        </div>
        <div>
          <label className="label" htmlFor="puborder">Sort</label>
          <select id="puborder" className="input" value={filters.order} onChange={set('order')}>
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
          </select>
        </div>
      </div>
      <Alert>{error}</Alert>
      {data === null && !error && <Spinner />}
      {data?.length === 0 && <p className="text-slate-600">{filters.q ? 'No public match with that player.' : 'No public matches yet.'}</p>}
      {data?.length > 0 && (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {data.map((m) => (
            <li key={m.id}>
              <Link to={`/public/${m.id}`} className="card block h-full transition hover:border-emerald-400 hover:shadow">
                <h2 className="font-semibold">{m.title}</h2>
                <p className="text-sm text-slate-700">{m.player1_name} vs {m.player2_name}</p>
                <p className="mt-2 text-xs text-slate-500">
                  Published {formatDate(m.published_at || m.created_at)}
                  {m.duration_s ? ` · ${formatDuration(m.duration_s)}` : ''}
                </p>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

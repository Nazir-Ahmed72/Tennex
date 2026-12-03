// My Matches (M5; FR5.1-FR5.6, FR6.8) for every signed-in user, and All Matches for administrators
// (UI-2: an administrator sees every user's uploads there, with who uploaded them).
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { matches as matchesApi } from '../api/endpoints'
import { MatchFilters, MatchTable } from '../components/MatchTable'
import { Alert, Spinner } from '../components/ui'
import { usePolling } from '../lib/usePolling'

export default function Matches({ scope = 'mine' }) {
  const all = scope === 'all'
  const [filters, setFilters] = useState({ q: '', status: '', order: 'newest' })
  const { data, error } = usePolling(
    () => matchesApi.list({ ...filters, mine: all ? undefined : true }),
    [filters.q, filters.status, filters.order, all],
  )

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">{all ? 'All matches' : 'My matches'}</h1>
          <p className="text-sm text-slate-600">
            {all ? 'Every match uploaded by any user.' : 'Only you can see the matches you upload.'}
          </p>
        </div>
        <Link to="/upload" className="btn-primary">Upload match</Link>
      </div>
      <MatchFilters filters={filters} onChange={setFilters} />
      <Alert>{error}</Alert>
      {data === null && !error && <Spinner />}
      {data && (
        <MatchTable
          matches={data}
          showOwner={all}
          empty={filters.q || filters.status ? 'No matches match these filters.' : 'No matches yet. Upload a match video to start.'}
        />
      )}
    </div>
  )
}

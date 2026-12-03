// Publish Public Matches (M15; FR15.1-FR15.5), administrators only. Lists the matches administrators
// uploaded (only those can become public), with their state, and publishes or unpublishes them.
// Uploading a new public match is the normal Upload page, done while signed in as an administrator.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { admin } from '../api/endpoints'
import { Alert, Badge, Spinner } from '../components/ui'
import { formatDate, PUBLISH_STATE } from '../lib/format'
import { usePolling } from '../lib/usePolling'

export default function AdminPublish() {
  const [filters, setFilters] = useState({ q: '', state: '' })
  const [notice, setNotice] = useState(null)
  const [actionError, setActionError] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const { data, error, refresh } = usePolling(() => admin.publishable(filters), [filters.q, filters.state])
  const set = (key) => (e) => setFilters({ ...filters, [key]: e.target.value })

  async function act(m, publish) {
    setBusyId(m.id)
    setActionError(null)
    try {
      await (publish ? admin.publish(m.id) : admin.unpublish(m.id))
      setNotice(publish
        ? `"${m.title}" is now in the public area. Its overlay video is prepared on this PC if it is not ready yet.`
        : `"${m.title}" was removed from the public area. It is kept here.`)
      await refresh()
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Publish public matches</h1>
          <p className="text-sm text-slate-600">Only matches uploaded by an administrator can be published. Public matches can be
            watched by anyone without an account.</p>
        </div>
        <Link to="/upload" className="btn-primary">Upload a public match</Link>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[14rem] flex-1">
          <label className="label" htmlFor="pq">Search by player</label>
          <input id="pq" type="search" className="input" value={filters.q} onChange={set('q')} />
        </div>
        <div>
          <label className="label" htmlFor="pstate">State</label>
          <select id="pstate" className="input" value={filters.state} onChange={set('state')}>
            <option value="">All</option>
            {Object.entries(PUBLISH_STATE).map(([v, s]) => <option key={v} value={v}>{s.label}</option>)}
          </select>
        </div>
      </div>
      <Alert tone="green">{notice}</Alert>
      <Alert>{actionError || error}</Alert>
      {data === null && !error && <Spinner />}
      {data?.length === 0 && <p className="text-slate-600">No administrator uploads yet.</p>}
      {data?.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="min-w-full text-left text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-4 py-3 font-medium">Match</th>
                <th className="px-4 py-3 font-medium">Uploaded</th>
                <th className="px-4 py-3 font-medium">State</th>
                <th className="px-4 py-3 font-medium">Published</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.map((m) => (
                <tr key={m.id}>
                  <td className="px-4 py-3">
                    <Link to={`/matches/${m.id}`} className="font-medium text-emerald-800 hover:underline">{m.title}</Link>
                    <div className="text-xs text-slate-500">{m.player1_name} vs {m.player2_name}</div>
                  </td>
                  <td className="px-4 py-3 text-slate-600">{formatDate(m.created_at)}</td>
                  <td className="px-4 py-3"><Badge tone={PUBLISH_STATE[m.publish_state].tone}>{PUBLISH_STATE[m.publish_state].label}</Badge></td>
                  <td className="px-4 py-3 text-slate-600">{m.published_at ? formatDate(m.published_at) : '—'}</td>
                  <td className="px-4 py-3 text-right">
                    {m.publish_state === 'ready' && (
                      <button type="button" className="btn-primary" disabled={busyId === m.id} onClick={() => act(m, true)}>Publish</button>
                    )}
                    {m.publish_state === 'published' && (
                      <div className="flex justify-end gap-2">
                        <Link to={`/public/${m.id}`} className="btn-secondary">View as public</Link>
                        <button type="button" className="btn-secondary" disabled={busyId === m.id} onClick={() => act(m, false)}>Unpublish</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

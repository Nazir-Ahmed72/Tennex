// Load data now, reload when its inputs change, and refresh every few seconds so statuses and queue
// positions stay current without reloading the page (USE-1).
import { useCallback, useEffect, useState } from 'react'
import { errorMessage } from '../api/client'

export function usePolling(load, deps, intervalMs = 5000) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(load, deps)

  const refresh = useCallback(async () => {
    try {
      setData(await run())
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [run])

  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const value = await run()
        if (alive) {
          setData(value)
          setError(null)
        }
      } catch (err) {
        if (alive) setError(errorMessage(err))
      }
    }
    tick()
    const timer = intervalMs ? setInterval(tick, intervalMs) : null
    return () => {
      alive = false
      if (timer) clearInterval(timer)
    }
  }, [run, intervalMs])

  return { data, error, refresh }
}

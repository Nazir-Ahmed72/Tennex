// Live processing status over the WebSocket /ws/matches/{id} (FR7.1, FR7.3).
// The login token is sent as the first message (backend/app/api/routes/ws.py); the server then
// sends {"type": "status" | "error", "payload": {...}} and closes when the match is done.
import { useEffect, useState } from 'react'
import { getToken } from '../api/client'

const RECONNECT_MS = 3000

export function useMatchStatus(matchId, enabled) {
  const [status, setStatus] = useState(null) // {status, progress, stage, message}
  const [error, setError] = useState(null)

  useEffect(() => {
    if (!enabled) return undefined
    let socket
    let retry
    let closed = false

    function connect() {
      const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
      socket = new WebSocket(`${scheme}://${window.location.host}/ws/matches/${matchId}`)
      socket.onopen = () => socket.send(JSON.stringify({ token: getToken() }))
      socket.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data)
          if (msg.type === 'status') setStatus(msg.payload)
          if (msg.type === 'error') setError(msg.payload?.message || 'Processing failed')
        } catch {
          // ignore anything that is not a WsMessage
        }
      }
      socket.onclose = (event) => {
        // 1000 = finished normally; 4401/4404 = not allowed. Anything else: the connection dropped.
        if (!closed && event.code !== 1000 && event.code !== 4401 && event.code !== 4404) {
          retry = setTimeout(connect, RECONNECT_MS)
        }
      }
    }

    connect()
    return () => {
      closed = true
      clearTimeout(retry)
      socket?.close()
    }
  }, [matchId, enabled])

  return { status, error }
}

// Who is signed in, and keeping the session alive while the user is active (SEC-6, FR22.12).
//
// The login token lasts 30 minutes. While the user does something (mouse, keys, touch), the
// token is renewed every few minutes through /api/auth/refresh. After 30 minutes without
// activity the token expires, the next request answers 401 and the user is sent to sign in.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { getStoredUser, getToken, setUnauthorizedHandler, storeSession } from '../api/client'
import { auth as authApi } from '../api/endpoints'

const REFRESH_EVERY_MS = 5 * 60 * 1000
const ACTIVITY_EVENTS = ['mousemove', 'keydown', 'click', 'touchstart', 'scroll']

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(() => (getToken() ? getStoredUser() : null))
  const [notice, setNotice] = useState(null) // e.g. "Your session has ended"
  const lastActivity = useRef(Date.now())

  const signOut = useCallback((message = null) => {
    storeSession(null)
    setUser(null)
    setNotice(message)
  }, [])

  const signIn = useCallback(async (login, password) => {
    const data = await authApi.login(login, password)
    storeSession(data.access_token, data.user)
    setUser(data.user)
    setNotice(null)
    return data.user
  }, [])

  useEffect(() => {
    setUnauthorizedHandler((message) => signOut(message || 'Your session has ended. Sign in again'))
  }, [signOut])

  useEffect(() => {
    if (!user) return undefined
    const mark = () => {
      lastActivity.current = Date.now()
    }
    ACTIVITY_EVENTS.forEach((e) => window.addEventListener(e, mark, { passive: true }))
    const timer = setInterval(async () => {
      if (Date.now() - lastActivity.current > REFRESH_EVERY_MS) return // idle: let the token run out
      try {
        const data = await authApi.refresh()
        storeSession(data.access_token, data.user)
        setUser(data.user)
      } catch {
        // a 401 is handled by the interceptor; a network blip is retried on the next tick
      }
    }, REFRESH_EVERY_MS)
    return () => {
      ACTIVITY_EVENTS.forEach((e) => window.removeEventListener(e, mark))
      clearInterval(timer)
    }
  }, [user])

  const value = useMemo(
    () => ({ user, signIn, signOut, notice, clearNotice: () => setNotice(null) }),
    [user, signIn, signOut, notice],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>')
  return ctx
}

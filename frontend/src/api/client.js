// One axios instance for the whole app (Scope: Axios for HTTP). It adds the login token to every
// request and turns any "session over" answer into a return to the sign-in page.
import axios from 'axios'

const TOKEN_KEY = 'tennex.token'
const USER_KEY = 'tennex.user'

export const api = axios.create({ baseURL: '/api' })

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function getStoredUser() {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}

export function storeSession(token, user) {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token)
      localStorage.setItem(USER_KEY, JSON.stringify(user))
    } else {
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem(USER_KEY)
    }
  } catch {
    // storage blocked (private window): the session lasts until the page is closed
  }
}

api.interceptors.request.use((config) => {
  const token = getToken()
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

// Called by the auth context so a 401 anywhere signs the user out (SEC-6: expired session).
let onUnauthorized = () => {}
export function setUnauthorizedHandler(handler) {
  onUnauthorized = handler
}

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const isLogin = error.config?.url?.startsWith('/auth/login')
    if (error.response?.status === 401 && !isLogin) onUnauthorized(errorMessage(error))
    return Promise.reject(error)
  },
)

// The API answers {"detail": {"code", "message"}}, or FastAPI's 422 list naming each bad field.
export function errorMessage(error, fallback = 'Something went wrong. Try again.') {
  const detail = error?.response?.data?.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && detail.message) return detail.message
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((d) => {
        const field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : ''
        const msg = String(d.msg || '').replace(/^Value error, /, '')
        return field && field !== 'body' ? `${String(field).replace(/_/g, ' ')}: ${msg}` : msg
      })
      .join('. ')
  }
  if (error?.response === undefined && error?.request) return 'The server is not reachable. Is the API running?'
  return fallback
}

export function errorCode(error) {
  const detail = error?.response?.data?.detail
  return detail && typeof detail === 'object' && !Array.isArray(detail) ? detail.code : undefined
}

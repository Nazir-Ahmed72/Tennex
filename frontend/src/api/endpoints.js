// Every backend call the pages make, in one place. Paths match backend/app/api/routes/.
import { api } from './client'

export const auth = {
  login: (login, password) => api.post('/auth/login', { login, password }).then((r) => r.data),
  register: (form) => api.post('/auth/register', form).then((r) => r.data),
  refresh: () => api.post('/auth/refresh').then((r) => r.data),
}

// Drop empty values so the API only sees the filters the user set.
const clean = (params) => Object.fromEntries(Object.entries(params || {}).filter(([, v]) => v !== '' && v != null))

export const admin = {
  users: (params) => api.get('/admin/users', { params: clean(params) }).then((r) => r.data),
  approve: (id) => api.post(`/admin/users/${id}/approve`).then((r) => r.data),
  reject: (id) => api.post(`/admin/users/${id}/reject`).then((r) => r.data),
  changeRole: (id, role) => api.post(`/admin/users/${id}/role`, { role }).then((r) => r.data),
  deactivate: (id) => api.post(`/admin/users/${id}/deactivate`).then((r) => r.data),
  reactivate: (id) => api.post(`/admin/users/${id}/reactivate`).then((r) => r.data),
  resetPassword: (id, password) =>
    api.post(`/admin/users/${id}/reset_password`, { password, password_confirm: password }).then((r) => r.data),
  publishable: (params) => api.get('/admin/publishable', { params: clean(params) }).then((r) => r.data),
  publish: (id) => api.post(`/admin/matches/${id}/publish`).then((r) => r.data),
  unpublish: (id) => api.post(`/admin/matches/${id}/unpublish`).then((r) => r.data),
}

export const tournaments = {
  list: () => api.get('/tournaments').then((r) => r.data),
  create: (body) => api.post('/tournaments', body).then((r) => r.data),
  get: (id) => api.get(`/tournaments/${id}`).then((r) => r.data),
  matches: (id, params) => api.get(`/tournaments/${id}/matches`, { params: clean(params) }).then((r) => r.data),
  otherMatches: (params) => api.get('/tournaments/other/matches', { params: clean(params) }).then((r) => r.data),
}

// Viewer area: no sign-in needed (FR3, FR4).
export const publicMatches = {
  list: (params) => api.get('/matches/public', { params: clean(params) }).then((r) => r.data),
  get: (id) => api.get(`/matches/public/${id}`).then((r) => r.data),
  overlayStatus: (id) => api.get(`/matches/public/${id}/overlay/status`).then((r) => r.data),
  overlayUrl: (id) => `/api/matches/public/${id}/overlay`,
}

export const matches = {
  list: (params) => api.get('/matches', { params: clean(params) }).then((r) => r.data),
  get: (id) => api.get(`/matches/${id}`).then((r) => r.data),
  remove: (id) => api.delete(`/matches/${id}`),
  retry: (id) => api.post(`/matches/${id}/retry`).then((r) => r.data),
  upload: (formData, onProgress) =>
    api
      .post('/matches', formData, {
        onUploadProgress: (e) => onProgress?.(e.total ? e.loaded / e.total : 0),
      })
      .then((r) => r.data),
  overlayStatus: (id) => api.get(`/matches/${id}/overlay/status`).then((r) => r.data),
  renderOverlay: (id) => api.post(`/matches/${id}/overlay`).then((r) => r.data),
  mediaToken: (id) => api.post(`/matches/${id}/media_token`).then((r) => r.data),
}

// A <video> element cannot send the login header, so its URL carries a media token (CI-6).
export function overlayUrl(id, mediaToken) {
  return `/api/matches/${id}/overlay?token=${encodeURIComponent(mediaToken)}`
}

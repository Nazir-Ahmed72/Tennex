// Every backend call the pages make, in one place. Paths match backend/app/api/routes/.
import { api } from './client'

export const auth = {
  login: (login, password) => api.post('/auth/login', { login, password }).then((r) => r.data),
  register: (form) => api.post('/auth/register', form).then((r) => r.data),
  refresh: () => api.post('/auth/refresh').then((r) => r.data),
}

export const admin = {
  users: (status) => api.get('/admin/users', { params: status ? { status } : {} }).then((r) => r.data),
  approve: (id) => api.post(`/admin/users/${id}/approve`).then((r) => r.data),
  reject: (id) => api.post(`/admin/users/${id}/reject`).then((r) => r.data),
}

export const matches = {
  list: () => api.get('/matches').then((r) => r.data),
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

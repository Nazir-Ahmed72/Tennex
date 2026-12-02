import { describe, expect, it } from 'vitest'
import { errorMessage } from './client'

const fail = (detail, status = 400) => ({ response: { status, data: { detail } } })

describe('errorMessage', () => {
  it('shows the API message', () => {
    expect(errorMessage(fail({ code: 'bad', message: 'Incorrect username or password' }))).toBe('Incorrect username or password')
  })
  it('names each invalid field of a 422 (USE-3)', () => {
    const detail = [{ loc: ['body', 'player1_name'], msg: 'String should have at least 2 characters' }]
    expect(errorMessage(fail(detail, 422))).toBe('player1 name: String should have at least 2 characters')
  })
  it('says when the server cannot be reached', () => {
    expect(errorMessage({ request: {} })).toMatch(/not reachable/)
  })
})

import { expect, it } from 'vitest'

import { servedProfileSet, startupProfileForConnection } from './startup-profile-restore'

const installed = [{ name: 'default' }, { name: 'lab' }, { name: 'work' }]

// A signed-in person: the roster reports their own root on every row, so a boot with
// no usable memory lands there instead of on `default`.
const owned = [
  { name: '01-bob', personal_profiles: ['01-bob'] },
  { name: 'default', personal_profiles: ['01-bob'] },
  { name: 'lab', personal_profiles: ['01-bob'] }
]

it.each([
  // `/api/status` gateway_shared_with is the served set; installed is not served.
  { name: 'remembered profile parked', status: { gateway_shared_with: ['default', 'work'] }, active: 'gone', remembered: 'lab', want: 'default' },
  { name: 'active profile parked', status: { gateway_shared_with: ['default', 'lab'] }, active: 'work', remembered: 'lab', want: 'lab' },
  { name: 'single-profile gateway keeps its own launch profile', status: { gateway_shared_with: [] }, active: 'work', want: null },
  { name: 'a served list never gains an unlisted default', status: { gateway_shared_with: ['work', 'lab'] }, active: 'gone', want: 'lab' },
  { name: 'active served', status: { gateway_shared_with: ['default', 'work'] }, active: 'work', want: null },
  // Unknown served set (no gateway, older backend, failed read): installed counts as served.
  { name: 'served set unknown', status: { gateway_shared_with: null }, active: 'work', want: null },
  { name: 'status read failed', status: null, active: 'gone', remembered: 'lab', want: 'lab' }
])('$name', ({ active, remembered, status, want }) => {
  expect(startupProfileForConnection(active, remembered, installed, servedProfileSet(status))).toBe(want)
})

it.each([
  { name: 'a person boots on their own root, not the launch home', active: 'default', want: '01-bob' },
  { name: 'a stale memory does not fall back to default', active: 'gone', remembered: 'gone-too', want: '01-bob' },
  { name: 'a remembered default is the launch home, not a workspace', active: 'gone', remembered: 'default', want: '01-bob' },
  { name: 'a remembered workspace the person uses is kept', active: 'gone', remembered: 'lab', want: 'lab' }
])('$name', ({ active, remembered, want }: { active: string; remembered?: string; want: string }) => {
  expect(startupProfileForConnection(active, remembered, owned, null)).toBe(want)
})

it('an unserved personal root changes nothing', () => {
  expect(startupProfileForConnection('gone', undefined, owned, new Set(['default', 'lab']))).toBe('default')
})

it('a roster naming nobody keeps the launch home', () => {
  expect(startupProfileForConnection('gone', undefined, [{ name: 'default' }, { name: 'lab' }], null)).toBe('default')
})

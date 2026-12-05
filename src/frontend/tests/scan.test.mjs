import assert from 'node:assert/strict'
import test from 'node:test'

import { describeScan } from '../src/scan.ts'

const probes = [{ role: 'lan', ip: '192.0.2.10', online: true, services: ['icmp'] }]

test('a scan that set the device to Available says so', () => {
  const result = describeScan({ online: true, probes, status_change: { old: 'missing', new: 'available' } })
  assert.equal(result.detail, 'online via LAN 192.0.2.10 (icmp); status changed from Missing to Available')
  assert.equal(result.cls, 'ok')
})

test('a scan that changed no status reads as before', () => {
  assert.equal(describeScan({ online: true, probes, status_change: null }).detail, 'online via LAN 192.0.2.10 (icmp)')
})

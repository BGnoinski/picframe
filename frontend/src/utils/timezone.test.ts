import { describe, expect, it } from 'vitest'
import { deviceTimeZone, suggestedTimeZone, timeZoneLabel } from './timezone'

const status = { timezone: 'America/Edmonton', timezones: ['America/Edmonton', 'Europe/Berlin'] }

describe('suggestedTimeZone', () => {
  it('offers the device zone when the frame can use it', () => {
    expect(suggestedTimeZone(status, 'Europe/Berlin')).toBe('Europe/Berlin')
  })

  it('offers nothing when the frame already uses it', () => {
    expect(suggestedTimeZone(status, 'America/Edmonton')).toBe('')
  })

  it('offers nothing for a zone the frame does not know', () => {
    expect(suggestedTimeZone(status, 'Mars/Olympus')).toBe('')
  })

  it('offers nothing before the status loads or without a device zone', () => {
    expect(suggestedTimeZone(null, 'Europe/Berlin')).toBe('')
    expect(suggestedTimeZone(status, '')).toBe('')
  })
})

describe('timeZoneLabel', () => {
  it('spaces out the parts and the underscores', () => {
    expect(timeZoneLabel('America/Argentina/Buenos_Aires')).toBe(
      'America / Argentina / Buenos Aires'
    )
    expect(timeZoneLabel('UTC')).toBe('UTC')
  })
})

describe('deviceTimeZone', () => {
  it('returns a string', () => {
    expect(typeof deviceTimeZone()).toBe('string')
  })
})

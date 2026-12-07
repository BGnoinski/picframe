import { describe, expect, it } from 'vitest'
import { isUpdateRunning, shortCommit, updateOutcomeTone } from './update'

describe('isUpdateRunning', () => {
  it('is true only while a job is working', () => {
    expect(isUpdateRunning('installing')).toBe(true)
    expect(isUpdateRunning('rolling_back')).toBe(true)
    expect(isUpdateRunning('done')).toBe(false)
    expect(isUpdateRunning('failed')).toBe(false)
    expect(isUpdateRunning(null)).toBe(false)
  })
})

describe('updateOutcomeTone', () => {
  it('maps finished states to a banner tone', () => {
    expect(updateOutcomeTone('done')).toBe('success')
    expect(updateOutcomeTone('up_to_date')).toBe('success')
    expect(updateOutcomeTone('rolled_back')).toBe('warning')
    expect(updateOutcomeTone('failed')).toBe('danger')
    expect(updateOutcomeTone('installing')).toBeNull()
    expect(updateOutcomeTone(null)).toBeNull()
  })
})

describe('shortCommit', () => {
  it('drops the g prefix and shortens', () => {
    expect(shortCommit('g02b21b835')).toBe('02b21b835')
    expect(shortCommit('ABCDEF1234567890')).toBe('abcdef123')
    expect(shortCommit('')).toBe('')
    expect(shortCommit(null)).toBe('')
  })
})

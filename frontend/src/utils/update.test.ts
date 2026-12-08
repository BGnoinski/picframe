import { describe, expect, it } from 'vitest'
import {
  isDefaultSource,
  isUpdateRunning,
  repoLabel,
  shortCommit,
  updateOutcomeTone
} from './update'

describe('repoLabel', () => {
  it('drops the scheme, .git and trailing slashes', () => {
    expect(repoLabel('https://github.com/BGnoinski/picframe.git')).toBe(
      'github.com/BGnoinski/picframe'
    )
    expect(repoLabel(' https://github.com/helgeerbe/picframe/ ')).toBe(
      'github.com/helgeerbe/picframe'
    )
    expect(repoLabel('')).toBe('')
    expect(repoLabel(null)).toBe('')
  })
})

describe('isDefaultSource', () => {
  const defaults = {
    default_repo_url: 'https://github.com/BGnoinski/picframe.git',
    default_branch: 'frame/stable'
  }

  it('treats the same repo written differently as the default', () => {
    expect(
      isDefaultSource({
        ...defaults,
        repo_url: 'https://github.com/bgnoinski/picframe',
        branch: 'frame/stable'
      })
    ).toBe(true)
  })

  it('is false for another repo or branch', () => {
    expect(
      isDefaultSource({
        ...defaults,
        repo_url: 'https://github.com/helgeerbe/picframe.git',
        branch: 'frame/stable'
      })
    ).toBe(false)
    expect(
      isDefaultSource({
        ...defaults,
        repo_url: defaults.default_repo_url,
        branch: 'main'
      })
    ).toBe(false)
  })
})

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

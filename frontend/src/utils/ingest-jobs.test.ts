import { describe, expect, it } from 'vitest'
import { summarizeIngestJobs, type IngestJob, type IngestState } from './ingest-jobs'

function job(filename: string, state: IngestState): IngestJob {
  return { filename, state, message: '' }
}

describe('summarizeIngestJobs', () => {
  it('counts finished uploads instead of listing them', () => {
    const summary = summarizeIngestJobs([
      job('a.jpg', 'done'),
      job('b.mov', 'queued'),
      job('c.jpg', 'done')
    ])
    expect(summary.doneCount).toBe(2)
    expect(summary.visible.map(j => j.filename)).toEqual(['b.mov'])
  })

  it('lists active work first, then waiting, then failures', () => {
    const summary = summarizeIngestJobs([
      job('failed.mov', 'failed'),
      job('waiting.mov', 'queued'),
      job('paused.mov', 'paused'),
      job('busy.mov', 'processing')
    ])
    expect(summary.visible.map(j => j.state)).toEqual(['processing', 'paused', 'queued', 'failed'])
  })

  it('shows the newest first within the same state', () => {
    const summary = summarizeIngestJobs([job('older.mov', 'queued'), job('newer.mov', 'queued')])
    expect(summary.visible.map(j => j.filename)).toEqual(['newer.mov', 'older.mov'])
  })

  it('reports nothing to list when everything is done', () => {
    expect(summarizeIngestJobs([job('a.jpg', 'done')])).toEqual({ visible: [], doneCount: 1 })
    expect(summarizeIngestJobs([])).toEqual({ visible: [], doneCount: 0 })
  })
})

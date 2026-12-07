export type IngestState = 'queued' | 'processing' | 'paused' | 'done' | 'failed'

export interface IngestJob {
  filename: string
  state: IngestState
  message: string
}

/** Display order for the Upload page: work happening now first, then work
 * waiting, then failures that need a look. Finished uploads are not listed. */
const STATE_ORDER: Record<Exclude<IngestState, 'done'>, number> = {
  processing: 0,
  paused: 1,
  queued: 2,
  failed: 3
}

export interface IngestJobSummary {
  /** Uploads still in progress or failed, in display order. */
  visible: IngestJob[]
  /** How many uploads finished and are on the frame. */
  doneCount: number
}

/**
 * Split the ingest jobs into what the Upload page lists and a count of the
 * finished ones. The server lists jobs oldest first; within each state the
 * newest is shown first, as the page did before.
 */
export function summarizeIngestJobs(jobs: readonly IngestJob[]): IngestJobSummary {
  const ranked: { job: IngestJob; rank: number; index: number }[] = []
  let doneCount = 0
  jobs.forEach((job, index) => {
    if (job.state === 'done') {
      doneCount += 1
      return
    }
    ranked.push({ job, rank: STATE_ORDER[job.state] ?? STATE_ORDER.queued, index })
  })
  ranked.sort((a, b) => a.rank - b.rank || b.index - a.index)
  return { visible: ranked.map(entry => entry.job), doneCount }
}

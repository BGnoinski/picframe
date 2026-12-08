export type UpdateJobState =
  | 'starting'
  | 'checking'
  | 'backing_up'
  | 'installing'
  | 'restarting'
  | 'verifying'
  | 'rolling_back'
  | 'done'
  | 'up_to_date'
  | 'rolled_back'
  | 'failed'

export interface UpdateJob {
  state: UpdateJobState | null
  message: string
  branch: string | null
  from_commit: string | null
  to_commit: string | null
  started_at: number | null
  finished_at: number | null
  updated_at: number | null
}

export interface UpdateStatus {
  current_version: string
  current_commit: string
  repo_url: string
  branch: string
  default_repo_url: string
  default_branch: string
  latest_commit: string | null
  update_available: boolean
  check_error: string | null
  supported: boolean
  unsupported_reason: string | null
  job: UpdateJob
  log_tail: string
}

const RUNNING: ReadonlySet<string> = new Set([
  'starting',
  'checking',
  'backing_up',
  'installing',
  'restarting',
  'verifying',
  'rolling_back'
])

/** True while an update job is still working. */
export function isUpdateRunning(state: string | null | undefined): boolean {
  return state != null && RUNNING.has(state)
}

/** Banner tone for a finished job, or null when there is nothing to report. */
export function updateOutcomeTone(
  state: string | null | undefined
): 'success' | 'warning' | 'danger' | null {
  switch (state) {
    case 'done':
    case 'up_to_date':
      return 'success'
    case 'rolled_back':
      return 'warning'
    case 'failed':
      return 'danger'
    default:
      return null
  }
}

/** A repository address shortened for display: "github.com/owner/picframe". */
export function repoLabel(url: string | null | undefined): string {
  if (!url) return ''
  return url
    .trim()
    .replace(/^https:\/\//i, '')
    .replace(/\.git$/i, '')
    .replace(/\/+$/, '')
}

/** True when the frame updates from the source it shipped with. */
export function isDefaultSource(
  status: Pick<UpdateStatus, 'repo_url' | 'branch' | 'default_repo_url' | 'default_branch'>
): boolean {
  return (
    repoLabel(status.repo_url).toLowerCase() === repoLabel(status.default_repo_url).toLowerCase() &&
    status.branch === status.default_branch
  )
}

/** First nine characters of a commit id, without setuptools-scm's "g" prefix. */
export function shortCommit(commit: string | null | undefined): string {
  if (!commit) return ''
  const text = commit.trim().toLowerCase()
  const hex = /^g[0-9a-f]+$/.test(text) ? text.slice(1) : text
  return hex.slice(0, 9)
}

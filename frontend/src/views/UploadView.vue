<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import axios from 'axios'
import { ArrowUpTrayIcon } from '@heroicons/vue/24/outline'
import EmptyState from '../components/ui/EmptyState.vue'
import PageHeader from '../components/ui/PageHeader.vue'
import Panel from '../components/ui/Panel.vue'
import StatusBanner from '../components/ui/StatusBanner.vue'
import { getApiErrorMessage } from '../utils/errors'
import { summarizeIngestJobs, type IngestJob, type IngestState } from '../utils/ingest-jobs'

const { t } = useI18n()
const apiBase = import.meta.env.DEV ? `http://${window.location.hostname}:9000/api` : '/api'
const POLL_INTERVAL_MS = 3000

const enabled = ref(true)
const authRequired = ref(false)
const jobs = ref<IngestJob[]>([])
const uploading = ref(false)
const progress = ref(0)
const uploadMessage = ref('')
const uploadError = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
let pollTimer: number | undefined

const stateClasses: Record<IngestState, string> = {
  queued: 'bg-gray-100 text-gray-700 dark:bg-gray-700 dark:text-gray-200',
  processing: 'bg-blue-100 text-blue-800 dark:bg-blue-900/50 dark:text-blue-200',
  paused: 'bg-amber-100 text-amber-800 dark:bg-amber-900/50 dark:text-amber-200',
  done: 'bg-green-100 text-green-800 dark:bg-green-900/50 dark:text-green-200',
  failed: 'bg-red-100 text-red-800 dark:bg-red-900/50 dark:text-red-200'
}

// Finished uploads collapse to a count; only work still to do (and failures)
// is listed, so a large batch does not bury the few files still in progress.
const jobSummary = computed(() => summarizeIngestJobs(jobs.value))

async function loadJobs() {
  try {
    const response = await axios.get(`${apiBase}/ingest/jobs`)
    authRequired.value = false
    enabled.value = Boolean(response.data.enabled)
    jobs.value = response.data.jobs || []
  } catch (error) {
    console.error('Failed to load ingest jobs:', error)
    if (axios.isAxiosError(error) && error.response?.status === 401) {
      authRequired.value = true
    }
  }
}

function openUploadAuth() {
  const path = import.meta.env.DEV ? `http://${window.location.hostname}:9000/upload` : '/upload'
  window.location.assign(path)
}

function chooseFiles() {
  fileInput.value?.click()
}

async function uploadFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  if (files.length === 0) return

  const formData = new FormData()
  for (const file of files) {
    formData.append('files', file, file.name)
  }

  uploading.value = true
  progress.value = 0
  uploadMessage.value = ''
  uploadError.value = ''
  try {
    const response = await axios.post(`${apiBase}/ingest/upload`, formData, {
      onUploadProgress: progressEvent => {
        if (progressEvent.total) {
          progress.value = Math.round((progressEvent.loaded / progressEvent.total) * 100)
        }
      }
    })
    uploadMessage.value = t('upload.uploaded', { count: response.data.files.length })
    await loadJobs()
  } catch (error) {
    if (axios.isAxiosError(error) && error.response?.status === 401) {
      authRequired.value = true
    } else {
      uploadError.value = getApiErrorMessage(error, t('upload.failed'))
    }
  } finally {
    uploading.value = false
    input.value = ''
  }
}

onMounted(() => {
  void loadJobs()
  pollTimer = window.setInterval(() => void loadJobs(), POLL_INTERVAL_MS)
})

onBeforeUnmount(() => {
  window.clearInterval(pollTimer)
})
</script>

<template>
  <div class="mx-auto max-w-3xl space-y-5 p-4 sm:p-6 lg:p-8">
    <PageHeader :title="t('upload.title')" :description="t('upload.description')" />

    <StatusBanner v-if="!enabled" tone="warning" :message="t('upload.disabled')" />

    <Panel v-if="authRequired" padded>
      <p class="text-sm text-gray-700 dark:text-gray-300">{{ t('upload.authRequired') }}</p>
      <button
        type="button"
        class="mt-3 rounded-md bg-indigo-600 px-3 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
        @click="openUploadAuth"
      >
        {{ t('upload.authenticate') }}
      </button>
    </Panel>

    <Panel padded>
      <input
        ref="fileInput"
        type="file"
        class="hidden"
        accept="image/*,video/*"
        multiple
        :disabled="!enabled || authRequired || uploading"
        @change="uploadFiles"
      />
      <button
        type="button"
        class="inline-flex w-full items-center justify-center rounded-lg bg-blue-600 px-4 py-4 text-base font-semibold text-white shadow-sm hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
        :disabled="!enabled || authRequired || uploading"
        @click="chooseFiles"
      >
        <ArrowUpTrayIcon class="mr-2 h-5 w-5" />
        {{ uploading ? t('upload.uploading', { percent: progress }) : t('upload.choose') }}
      </button>
      <div
        v-if="uploading"
        class="mt-3 h-2 overflow-hidden rounded-full bg-gray-200 dark:bg-gray-700"
        role="progressbar"
        :aria-valuenow="progress"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        <div class="h-full bg-blue-600 transition-all" :style="{ width: `${progress}%` }"></div>
      </div>
      <p class="mt-3 text-sm text-gray-500 dark:text-gray-400">{{ t('upload.hint') }}</p>
    </Panel>

    <StatusBanner v-if="uploadMessage" tone="success" :message="uploadMessage" />
    <StatusBanner v-if="uploadError" tone="danger" :message="uploadError" />

    <Panel padded>
      <h2 class="mb-3 text-base font-semibold text-gray-900 dark:text-gray-100">
        {{ t('upload.jobsTitle') }}
      </h2>
      <p v-if="jobSummary.doneCount > 0" class="mb-3 text-sm text-gray-600 dark:text-gray-300">
        {{ t('upload.doneSummary', { count: jobSummary.doneCount }) }}
      </p>
      <EmptyState v-if="jobSummary.visible.length === 0" :title="t('upload.empty')" />
      <ul v-else class="divide-y divide-gray-200 dark:divide-gray-700">
        <li
          v-for="job in jobSummary.visible"
          :key="job.filename"
          class="flex items-start justify-between gap-3 py-3"
        >
          <div class="min-w-0">
            <p class="truncate text-sm font-medium text-gray-900 dark:text-gray-100">
              {{ job.filename }}
            </p>
            <p v-if="job.message" class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
              {{ job.message }}
            </p>
          </div>
          <span
            class="shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium"
            :class="stateClasses[job.state]"
          >
            {{ t(`upload.states.${job.state}`) }}
          </span>
        </li>
      </ul>
    </Panel>
  </div>
</template>

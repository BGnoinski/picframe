<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import axios from 'axios'
import { ArrowDownTrayIcon, ArrowPathIcon } from '@heroicons/vue/24/outline'
import AppDialog from '../ui/AppDialog.vue'
import StatusBanner from '../ui/StatusBanner.vue'
import SettingsSection from './SettingsSection.vue'
import { getApiErrorMessage } from '../../utils/errors'
import {
  isDefaultSource,
  isUpdateRunning,
  repoLabel,
  shortCommit,
  updateOutcomeTone,
  type UpdateStatus
} from '../../utils/update'

const POLL_INTERVAL_MS = 3000

const { t } = useI18n()
const apiBase = import.meta.env.DEV ? `http://${window.location.hostname}:9000/api` : '/api'

const status = ref<UpdateStatus | null>(null)
const checking = ref(false)
const starting = ref(false)
const confirmOpen = ref(false)
const loadError = ref('')
const startError = ref('')
// The API is unreachable while picframe restarts; that is expected mid-update.
const serverRestarting = ref(false)
const commitWhenStarted = ref('')
let pollTimer: number | undefined

// Where updates come from (repository + branch).
const editingSource = ref(false)
const sourceRepo = ref('')
const sourceBranch = ref('')
const savingSource = ref(false)
const sourceError = ref('')
const usingDefaultSource = computed(() => (status.value ? isDefaultSource(status.value) : true))

function openSourceEditor() {
  sourceRepo.value = status.value?.repo_url ?? ''
  sourceBranch.value = status.value?.branch ?? ''
  sourceError.value = ''
  editingSource.value = true
}

function fillDefaultSource() {
  sourceRepo.value = status.value?.default_repo_url ?? ''
  sourceBranch.value = status.value?.default_branch ?? ''
}

async function saveSource() {
  savingSource.value = true
  sourceError.value = ''
  try {
    const response = await axios.put<UpdateStatus>(`${apiBase}/system/update/source`, {
      repo_url: sourceRepo.value.trim(),
      branch: sourceBranch.value.trim()
    })
    status.value = response.data
    editingSource.value = false
  } catch (error) {
    sourceError.value = getApiErrorMessage(error, t('settings.updates.source.saveFailed'))
  } finally {
    savingSource.value = false
  }
}

const jobState = computed(() => status.value?.job?.state ?? null)
const running = computed(() => isUpdateRunning(jobState.value) || serverRestarting.value)
const outcomeTone = computed(() => updateOutcomeTone(jobState.value))
const updatedThisVisit = computed(
  () =>
    jobState.value === 'done' &&
    commitWhenStarted.value !== '' &&
    shortCommit(status.value?.current_commit) !== commitWhenStarted.value
)

const stepLabel = computed(() => {
  if (serverRestarting.value) return t('settings.updates.states.restarting')
  const state = jobState.value
  return state ? t(`settings.updates.states.${state}`) : ''
})

async function load(checkRemote: boolean) {
  try {
    const response = await axios.get<UpdateStatus>(`${apiBase}/system/update`, {
      params: { check_remote: checkRemote }
    })
    status.value = response.data
    loadError.value = ''
    serverRestarting.value = false
  } catch (error) {
    if (isUpdateRunning(jobState.value) || serverRestarting.value) {
      serverRestarting.value = true
    } else {
      loadError.value = getApiErrorMessage(error, t('settings.updates.loadFailed'))
    }
  }
  schedulePoll()
}

function schedulePoll() {
  window.clearTimeout(pollTimer)
  if (running.value) {
    pollTimer = window.setTimeout(() => void load(false), POLL_INTERVAL_MS)
  }
}

async function checkNow() {
  checking.value = true
  await load(true)
  checking.value = false
}

async function startUpdate() {
  confirmOpen.value = false
  starting.value = true
  startError.value = ''
  commitWhenStarted.value = shortCommit(status.value?.current_commit)
  try {
    await axios.post(`${apiBase}/system/update`)
    await load(false)
  } catch (error) {
    startError.value = getApiErrorMessage(error, t('settings.updates.startFailed'))
  } finally {
    starting.value = false
  }
}

function reloadPage() {
  window.location.reload()
}

onMounted(() => {
  void checkNow()
})

onBeforeUnmount(() => {
  window.clearTimeout(pollTimer)
})
</script>

<template>
  <SettingsSection
    id="settings-updates"
    :title="t('settings.updates.title')"
    :description="t('settings.updates.description')"
    default-open
  >
    <div class="space-y-4">
      <StatusBanner v-if="loadError" tone="danger" :message="loadError" />

      <dl
        v-if="status"
        class="divide-y divide-gray-100 rounded-lg border border-gray-200 text-sm dark:divide-gray-700 dark:border-gray-700"
      >
        <div class="flex justify-between gap-3 px-4 py-3">
          <dt class="text-gray-500 dark:text-gray-400">{{ t('settings.updates.installed') }}</dt>
          <dd class="text-right font-medium text-gray-900 dark:text-gray-100">
            {{ shortCommit(status.current_commit) || status.current_version }}
            <span class="block text-xs font-normal text-gray-500 dark:text-gray-400">
              {{ status.current_version }}
            </span>
          </dd>
        </div>
        <div class="flex justify-between gap-3 px-4 py-3">
          <dt class="text-gray-500 dark:text-gray-400">
            {{ t('settings.updates.latest', { branch: status.branch }) }}
          </dt>
          <dd class="text-right font-medium text-gray-900 dark:text-gray-100">
            <template v-if="status.latest_commit">
              {{ shortCommit(status.latest_commit) }}
            </template>
            <template v-else-if="status.check_error">
              <span class="text-red-600 dark:text-red-400">{{
                t('settings.updates.checkFailed')
              }}</span>
            </template>
            <template v-else>-</template>
          </dd>
        </div>
        <div class="flex items-start justify-between gap-3 px-4 py-3">
          <dt class="text-gray-500 dark:text-gray-400">{{ t('settings.updates.source.label') }}</dt>
          <dd class="min-w-0 text-right text-gray-900 dark:text-gray-100">
            <span class="block break-all font-medium">{{ repoLabel(status.repo_url) }}</span>
            <span class="block text-xs text-gray-500 dark:text-gray-400">
              {{ t('settings.updates.source.branch', { branch: status.branch }) }}
              <template v-if="usingDefaultSource">
                ({{ t('settings.updates.source.default') }})
              </template>
            </span>
            <button
              v-if="!editingSource"
              type="button"
              class="mt-1 text-xs font-semibold text-indigo-600 hover:text-indigo-500 disabled:opacity-50 dark:text-indigo-400"
              :disabled="running"
              @click="openSourceEditor"
            >
              {{ t('settings.updates.source.change') }}
            </button>
          </dd>
        </div>
      </dl>

      <form
        v-if="status && editingSource"
        class="space-y-3 rounded-lg border border-gray-200 p-4 dark:border-gray-700"
        @submit.prevent="saveSource"
      >
        <p class="text-sm text-gray-600 dark:text-gray-300">
          {{ t('settings.updates.source.hint') }}
        </p>
        <label class="block text-sm">
          <span class="font-medium text-gray-700 dark:text-gray-200">{{
            t('settings.updates.source.repoLabel')
          }}</span>
          <input
            v-model="sourceRepo"
            type="url"
            inputmode="url"
            autocapitalize="off"
            autocomplete="off"
            spellcheck="false"
            required
            placeholder="https://github.com/owner/picframe.git"
            class="mt-1 block w-full rounded-lg border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 shadow-sm focus:border-indigo-500 focus:ring-indigo-500 dark:border-gray-600 dark:bg-gray-700 dark:text-white"
          />
        </label>
        <label class="block text-sm">
          <span class="font-medium text-gray-700 dark:text-gray-200">{{
            t('settings.updates.source.branchLabel')
          }}</span>
          <input
            v-model="sourceBranch"
            type="text"
            autocapitalize="off"
            autocomplete="off"
            spellcheck="false"
            required
            placeholder="main"
            class="mt-1 block w-full rounded-lg border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 shadow-sm focus:border-indigo-500 focus:ring-indigo-500 dark:border-gray-600 dark:bg-gray-700 dark:text-white"
          />
        </label>
        <StatusBanner v-if="sourceError" tone="danger" :message="sourceError" />
        <div class="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            class="inline-flex items-center rounded-lg bg-indigo-600 px-3 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="savingSource || running"
          >
            <ArrowPathIcon v-if="savingSource" class="mr-2 h-4 w-4 animate-spin" />
            {{ t('settings.updates.source.save') }}
          </button>
          <button
            type="button"
            class="rounded-lg border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="savingSource"
            @click="fillDefaultSource"
          >
            {{ t('settings.updates.source.useDefault') }}
          </button>
          <button
            type="button"
            class="rounded-lg px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="savingSource"
            @click="editingSource = false"
          >
            {{ t('settings.updates.cancel') }}
          </button>
        </div>
      </form>

      <p v-if="status?.check_error" class="text-xs text-gray-500 dark:text-gray-400">
        {{ status.check_error }}
      </p>

      <StatusBanner
        v-if="status && !status.supported"
        tone="warning"
        :message="t('settings.updates.unsupported', { reason: status.unsupported_reason || '' })"
      />

      <div
        v-if="running"
        class="flex items-center gap-3 rounded-lg border border-blue-200 bg-blue-50 p-4 text-sm text-blue-800 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-200"
        role="status"
      >
        <ArrowPathIcon class="h-5 w-5 shrink-0 animate-spin" />
        <div>
          <p class="font-semibold">{{ stepLabel }}</p>
          <p class="mt-0.5">{{ t('settings.updates.runningHint') }}</p>
        </div>
      </div>

      <StatusBanner
        v-else-if="outcomeTone && status?.job?.message"
        :tone="outcomeTone"
        :title="t(`settings.updates.states.${jobState}`)"
        :message="status.job.message"
      >
        <template v-if="updatedThisVisit" #actions>
          <button
            type="button"
            class="rounded-md bg-white px-3 py-1.5 text-sm font-semibold text-gray-900 shadow-sm ring-1 ring-gray-300 hover:bg-gray-50"
            @click="reloadPage"
          >
            {{ t('settings.updates.reload') }}
          </button>
        </template>
      </StatusBanner>

      <StatusBanner v-if="startError" tone="danger" :message="startError" />

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="inline-flex items-center rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="!status?.supported || !status?.update_available || running || starting"
          @click="confirmOpen = true"
        >
          <ArrowDownTrayIcon class="mr-2 h-4 w-4" />
          {{ t('settings.updates.updateNow') }}
        </button>
        <button
          type="button"
          class="inline-flex items-center rounded-lg border border-gray-300 px-4 py-2.5 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          :disabled="checking || running"
          @click="checkNow"
        >
          <ArrowPathIcon class="mr-2 h-4 w-4" :class="checking ? 'animate-spin' : ''" />
          {{ t('settings.updates.checkAgain') }}
        </button>
        <span
          v-if="status && !running && status.latest_commit"
          class="text-sm"
          :class="
            status.update_available
              ? 'font-semibold text-indigo-700 dark:text-indigo-300'
              : 'text-gray-500 dark:text-gray-400'
          "
        >
          {{
            status.update_available
              ? t('settings.updates.available')
              : t('settings.updates.upToDate')
          }}
        </span>
      </div>

      <details v-if="status?.log_tail" class="text-xs">
        <summary class="cursor-pointer text-gray-500 dark:text-gray-400">
          {{ t('settings.updates.showLog') }}
        </summary>
        <pre
          class="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded bg-gray-900 p-3 text-gray-100"
          >{{ status.log_tail }}</pre>
      </details>
    </div>

    <AppDialog
      :open="confirmOpen"
      :title="t('settings.updates.confirmTitle')"
      :description="t('settings.updates.confirmBody')"
      max-width="sm"
      @close="confirmOpen = false"
    >
      <template #footer>
        <div class="flex justify-end gap-2">
          <button
            type="button"
            class="rounded-md px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-700"
            @click="confirmOpen = false"
          >
            {{ t('settings.updates.cancel') }}
          </button>
          <button
            type="button"
            class="rounded-md bg-indigo-600 px-3 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
            @click="startUpdate"
          >
            {{ t('settings.updates.updateNow') }}
          </button>
        </div>
      </template>
    </AppDialog>
  </SettingsSection>
</template>

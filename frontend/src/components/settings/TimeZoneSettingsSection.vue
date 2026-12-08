<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import axios from 'axios'
import { ArrowPathIcon } from '@heroicons/vue/24/outline'
import StatusBanner from '../ui/StatusBanner.vue'
import FieldRow from './FieldRow.vue'
import SettingsSection from './SettingsSection.vue'
import { getApiErrorMessage } from '../../utils/errors'
import { suggestedTimeZone, timeZoneLabel, type TimeZoneStatus } from '../../utils/timezone'

const { t } = useI18n()
const apiBase = import.meta.env.DEV ? `http://${window.location.hostname}:9000/api` : '/api'

const status = ref<TimeZoneStatus | null>(null)
const selected = ref('')
const saving = ref(false)
const loadError = ref('')
const saveError = ref('')
const savedZone = ref('')

const suggestion = computed(() => suggestedTimeZone(status.value))
const changed = computed(() => !!status.value && selected.value !== status.value.timezone)

async function load() {
  try {
    const response = await axios.get<TimeZoneStatus>(`${apiBase}/system/timezone`)
    status.value = response.data
    selected.value = response.data.timezone
    loadError.value = ''
  } catch (error) {
    loadError.value = getApiErrorMessage(error, t('settings.timeZone.loadFailed'))
  }
}

async function save(zone: string) {
  saving.value = true
  saveError.value = ''
  savedZone.value = ''
  try {
    const response = await axios.put<TimeZoneStatus>(`${apiBase}/system/timezone`, {
      timezone: zone
    })
    status.value = response.data
    selected.value = response.data.timezone
    savedZone.value = response.data.timezone
  } catch (error) {
    saveError.value = getApiErrorMessage(error, t('settings.timeZone.saveFailed'))
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <SettingsSection
    id="settings-time-zone"
    :title="t('settings.timeZone.title')"
    :description="t('settings.timeZone.description')"
    default-open
  >
    <StatusBanner v-if="loadError" tone="danger" :message="loadError" />
    <FieldRow
      v-if="status"
      :label="t('settings.timeZone.label')"
      :help="t('settings.timeZone.help')"
    >
      <div class="space-y-3">
        <select
          v-model="selected"
          data-testid="settings-time-zone"
          class="block w-full rounded-lg border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 shadow-sm focus:border-indigo-500 focus:ring-indigo-500 dark:border-gray-600 dark:bg-gray-700 dark:text-white"
          :disabled="saving"
        >
          <option v-for="zone in status.timezones" :key="zone" :value="zone">
            {{ timeZoneLabel(zone) }}
          </option>
        </select>
        <div class="flex flex-wrap items-center gap-2">
          <button
            type="button"
            class="inline-flex items-center rounded-lg bg-indigo-600 px-3 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="saving || !changed"
            @click="save(selected)"
          >
            <ArrowPathIcon v-if="saving" class="mr-2 h-4 w-4 animate-spin" />
            {{ t('settings.timeZone.apply') }}
          </button>
          <button
            v-if="suggestion"
            type="button"
            class="rounded-lg border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="saving"
            @click="save(suggestion)"
          >
            {{ t('settings.timeZone.useDevice', { zone: timeZoneLabel(suggestion) }) }}
          </button>
        </div>
        <StatusBanner v-if="saveError" tone="danger" :message="saveError" />
        <StatusBanner
          v-else-if="savedZone"
          tone="success"
          :message="t('settings.timeZone.saved', { zone: timeZoneLabel(savedZone) })"
        />
      </div>
    </FieldRow>
  </SettingsSection>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import axios from 'axios'
import { ArrowPathIcon, LockClosedIcon, WifiIcon } from '@heroicons/vue/24/outline'
import FieldRow from './FieldRow.vue'
import PasswordField from './PasswordField.vue'
import SettingsSection from './SettingsSection.vue'
import StatusBanner from '../ui/StatusBanner.vue'
import { getApiErrorMessage } from '../../utils/errors'

interface NetworkStatus {
  connected: boolean
  connection: string | null
  device_type: string | null
  wifi_available: boolean
  hostname: string | null
  ip_address: string | null
}

interface WifiNetwork {
  ssid: string
  signal: number
  secured: boolean
  in_use: boolean
}

const { t } = useI18n()
const apiBase = import.meta.env.DEV ? `http://${window.location.hostname}:9000/api` : '/api'
// The frame waits up to 60 seconds for a connection to come up.
const CONNECT_TIMEOUT_MS = 75000

const status = ref<NetworkStatus | null>(null)
const networks = ref<WifiNetwork[]>([])
const selectedSsid = ref('')
const password = ref('')
const scanning = ref(false)
const connecting = ref(false)
const message = ref('')
const error = ref('')

const selectedNetwork = computed(() => networks.value.find(n => n.ssid === selectedSsid.value))

const statusText = computed(() => {
  if (!status.value) return ''
  if (!status.value.connected) return t('settings.wifi.notConnected')
  return t('settings.wifi.connectedTo', {
    name: status.value.connection || t('settings.wifi.unknownNetwork'),
    type: status.value.device_type || ''
  })
})

const frameAddresses = computed(() => {
  if (!status.value?.connected) return []
  const port = window.location.port ? `:${window.location.port}` : ''
  return [status.value.hostname, status.value.ip_address]
    .filter((host): host is string => Boolean(host))
    .map(host => `${window.location.protocol}//${host}${port}/`)
})

async function loadStatus() {
  try {
    const response = await axios.get(`${apiBase}/network/status`)
    status.value = response.data
  } catch (e) {
    error.value = getApiErrorMessage(e, t('settings.wifi.statusFailed'))
  }
}

async function scan() {
  scanning.value = true
  error.value = ''
  message.value = ''
  try {
    const response = await axios.get(`${apiBase}/network/wifi`)
    networks.value = response.data.networks || []
  } catch (e) {
    error.value = getApiErrorMessage(e, t('settings.wifi.scanFailed'))
  } finally {
    scanning.value = false
  }
}

function selectNetwork(network: WifiNetwork) {
  selectedSsid.value = network.ssid
  password.value = ''
  message.value = ''
  error.value = ''
}

async function connect() {
  if (!selectedNetwork.value) return
  connecting.value = true
  error.value = ''
  message.value = ''
  try {
    const response = await axios.post(
      `${apiBase}/network/wifi/connect`,
      {
        ssid: selectedNetwork.value.ssid,
        password: selectedNetwork.value.secured ? password.value : null
      },
      { timeout: CONNECT_TIMEOUT_MS }
    )
    message.value = response.data.message
    password.value = ''
    await loadStatus()
    await scan()
  } catch (e) {
    // No response usually means this browser lost its connection while the
    // frame switched networks, which can happen even when the switch worked.
    error.value =
      axios.isAxiosError(e) && !e.response
        ? t('settings.wifi.connectionLost')
        : getApiErrorMessage(e, t('settings.wifi.connectFailed'))
  } finally {
    connecting.value = false
  }
}

onMounted(() => {
  void loadStatus()
})
</script>

<template>
  <SettingsSection
    id="settings-http-wifi"
    :title="t('settings.wifi.title')"
    :description="t('settings.wifi.description')"
  >
    <p class="text-sm text-gray-700 dark:text-gray-300">{{ statusText }}</p>

    <div v-if="frameAddresses.length > 0" class="text-sm text-gray-700 dark:text-gray-300">
      <p>{{ t('settings.wifi.addresses') }}</p>
      <ul class="mt-1 space-y-0.5">
        <li v-for="address in frameAddresses" :key="address">
          <a :href="address" class="font-mono text-indigo-600 hover:underline dark:text-indigo-400">
            {{ address }}
          </a>
        </li>
      </ul>
    </div>

    <StatusBanner
      v-if="status && !status.wifi_available"
      tone="info"
      :message="t('settings.wifi.unavailable')"
    />

    <div>
      <button
        type="button"
        class="inline-flex items-center rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 shadow-sm hover:bg-gray-50 disabled:opacity-50 dark:border-gray-600 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
        :disabled="scanning"
        @click="scan"
      >
        <ArrowPathIcon class="mr-2 h-4 w-4" :class="{ 'animate-spin': scanning }" />
        {{ scanning ? t('settings.wifi.scanning') : t('settings.wifi.scan') }}
      </button>
    </div>

    <ul
      v-if="networks.length > 0"
      class="divide-y divide-gray-200 rounded-lg border border-gray-200 dark:divide-gray-700 dark:border-gray-700"
    >
      <li v-for="network in networks" :key="network.ssid">
        <button
          type="button"
          class="flex w-full items-center justify-between gap-3 px-3 py-2.5 text-left text-sm hover:bg-gray-50 dark:hover:bg-gray-700/50"
          :class="{ 'bg-indigo-50 dark:bg-indigo-900/30': network.ssid === selectedSsid }"
          @click="selectNetwork(network)"
        >
          <span class="flex min-w-0 items-center gap-2">
            <WifiIcon class="h-4 w-4 shrink-0 text-gray-500" />
            <span class="truncate text-gray-900 dark:text-gray-100">{{ network.ssid }}</span>
            <span
              v-if="network.in_use"
              class="shrink-0 rounded-full bg-green-100 px-2 py-0.5 text-xs font-medium text-green-800 dark:bg-green-900/50 dark:text-green-200"
            >
              {{ t('settings.wifi.inUse') }}
            </span>
          </span>
          <span class="flex shrink-0 items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
            <LockClosedIcon v-if="network.secured" class="h-3.5 w-3.5" />
            {{ network.signal }}%
          </span>
        </button>
      </li>
    </ul>

    <template v-if="selectedNetwork">
      <FieldRow v-if="selectedNetwork.secured" :label="t('settings.wifi.password')">
        <PasswordField v-model="password" />
      </FieldRow>
      <p class="text-xs leading-relaxed text-amber-700 dark:text-amber-300">
        {{ t('settings.wifi.switchWarning') }}
      </p>
      <div>
        <button
          type="button"
          class="inline-flex items-center rounded-lg bg-indigo-600 px-3 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:opacity-50"
          :disabled="connecting || (selectedNetwork.secured && password.length === 0)"
          @click="connect"
        >
          {{
            connecting
              ? t('settings.wifi.connecting')
              : t('settings.wifi.connect', { name: selectedNetwork.ssid })
          }}
        </button>
      </div>
    </template>

    <StatusBanner v-if="message" tone="success" :message="message" />
    <StatusBanner v-if="error" tone="danger" :message="error" />
  </SettingsSection>
</template>

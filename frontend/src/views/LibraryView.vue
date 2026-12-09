<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import axios from 'axios'
import {
  ArrowDownTrayIcon,
  ArrowUturnLeftIcon,
  CheckCircleIcon,
  FilmIcon,
  PhotoIcon,
  TrashIcon
} from '@heroicons/vue/24/outline'
import AppDialog from '../components/ui/AppDialog.vue'
import AppSheet from '../components/ui/AppSheet.vue'
import EmptyState from '../components/ui/EmptyState.vue'
import PageHeader from '../components/ui/PageHeader.vue'
import Panel from '../components/ui/Panel.vue'
import StatusBanner from '../components/ui/StatusBanner.vue'
import { getApiErrorMessage } from '../utils/errors'
import {
  daysUntil,
  folderOf,
  formatDuration,
  formatFileSize,
  mergeLibraryPage,
  toggleSelected,
  type BinItem,
  type LibraryFilter,
  type LibraryItem,
  type LibraryItemDetail,
  type LibraryItemsPage
} from '../utils/library'

type Tab = LibraryFilter | 'bin'

const PAGE_SIZE = 120
const GRID_THUMBNAIL = 300
const PREVIEW_THUMBNAIL = 1024

const { t, locale } = useI18n()
const apiBase = import.meta.env.DEV ? `http://${window.location.hostname}:9000/api` : '/api'

const tab = ref<Tab>('all')
const items = ref<LibraryItem[]>([])
const total = ref(0)
const photoCount = ref(0)
const videoCount = ref(0)
const loading = ref(false)
const loadError = ref('')
const statusMessage = ref('')
const statusTone = ref<'success' | 'danger'>('success')
const brokenThumbnails = ref(new Set<string>())

const selecting = ref(false)
const selected = ref(new Set<number>())
const confirmDeleteIds = ref<number[]>([])
const deleting = ref(false)

const detail = ref<LibraryItemDetail | null>(null)
const detailOpen = ref(false)

const binItems = ref<BinItem[]>([])
const binRetentionDays = ref(30)
const confirmEmptyBin = ref(false)
const binBusy = ref(false)

const tabs = computed(() => [
  { key: 'all' as Tab, label: t('library.tabs.all'), count: photoCount.value + videoCount.value },
  { key: 'image' as Tab, label: t('library.tabs.photos'), count: photoCount.value },
  { key: 'video' as Tab, label: t('library.tabs.videos'), count: videoCount.value },
  { key: 'bin' as Tab, label: t('library.tabs.bin'), count: binItems.value.length }
])

const hasMore = computed(() => items.value.length < total.value)

function thumbnailUrl(id: number, size: number): string {
  return `${apiBase}/library/items/${id}/thumbnail?size=${size}`
}

function fileUrl(id: number): string {
  return `${apiBase}/library/items/${id}/file`
}

function downloadUrl(id: number): string {
  return `${fileUrl(id)}?download=true`
}

// One item downloads as itself; several come as one zip.
const selectedDownloadUrl = computed(() => {
  const ids = [...selected.value]
  if (ids.length === 1) return downloadUrl(ids[0])
  const query = ids.map(id => `ids=${id}`).join('&')
  return `${apiBase}/library/download?${query}`
})

function binThumbnailUrl(name: string): string {
  return `${apiBase}/library/bin/${encodeURIComponent(name)}/thumbnail?size=${GRID_THUMBNAIL}`
}

function markBroken(key: string) {
  brokenThumbnails.value = new Set(brokenThumbnails.value).add(key)
}

function formatDate(seconds: number | null | undefined): string {
  if (!seconds) return ''
  return new Date(seconds * 1000).toLocaleString(locale.value, {
    dateStyle: 'medium',
    timeStyle: 'short'
  })
}

function showStatus(message: string, tone: 'success' | 'danger' = 'success') {
  statusMessage.value = message
  statusTone.value = tone
}

async function loadItems(reset: boolean) {
  if (tab.value === 'bin') return
  loading.value = true
  loadError.value = ''
  try {
    const response = await axios.get<LibraryItemsPage>(`${apiBase}/library/items`, {
      params: {
        media_type: tab.value,
        offset: reset ? 0 : items.value.length,
        limit: PAGE_SIZE
      }
    })
    const page = response.data
    items.value = reset ? page.items : mergeLibraryPage(items.value, page.items)
    total.value = page.total
    photoCount.value = page.photo_count
    videoCount.value = page.video_count
  } catch (error) {
    loadError.value = getApiErrorMessage(error, t('library.loadFailed'))
  } finally {
    loading.value = false
  }
}

async function loadBin() {
  try {
    const response = await axios.get(`${apiBase}/library/bin`)
    binItems.value = response.data.items || []
    binRetentionDays.value = response.data.retention_days || 30
  } catch (error) {
    loadError.value = getApiErrorMessage(error, t('library.loadFailed'))
  }
}

function startSelecting() {
  selecting.value = true
  selected.value = new Set()
}

function stopSelecting() {
  selecting.value = false
  selected.value = new Set()
}

async function openItem(item: LibraryItem) {
  if (selecting.value) {
    selected.value = toggleSelected(selected.value, item.id)
    return
  }
  try {
    const response = await axios.get<LibraryItemDetail>(`${apiBase}/library/items/${item.id}`)
    detail.value = response.data
    detailOpen.value = true
  } catch (error) {
    showStatus(getApiErrorMessage(error, t('library.loadFailed')), 'danger')
  }
}

function askDelete(ids: number[]) {
  if (ids.length > 0) confirmDeleteIds.value = ids
}

async function confirmDelete() {
  const ids = confirmDeleteIds.value
  deleting.value = true
  try {
    const response = await axios.post(`${apiBase}/library/trash`, { media_ids: ids })
    const trashed: number[] = response.data.trashed || []
    const failed: unknown[] = response.data.failed || []
    const gone = new Set(trashed)
    items.value = items.value.filter(item => !gone.has(item.id))
    if (failed.length > 0) {
      showStatus(
        t('library.deletePartial', { done: trashed.length, failed: failed.length }),
        'danger'
      )
    } else {
      showStatus(t('library.deleted', { count: trashed.length }))
    }
    confirmDeleteIds.value = []
    detailOpen.value = false
    stopSelecting()
    await Promise.all([loadItems(true), loadBin()])
  } catch (error) {
    showStatus(getApiErrorMessage(error, t('library.deleteFailed')), 'danger')
  } finally {
    deleting.value = false
  }
}

async function restore(names: string[]) {
  binBusy.value = true
  try {
    const response = await axios.post(`${apiBase}/library/bin/restore`, { names })
    const restored: string[] = response.data.restored || []
    showStatus(t('library.restored', { count: restored.length }))
    await loadBin()
    // The frame re-indexes restored files within a few seconds.
    window.setTimeout(() => void loadItems(true), 3000)
  } catch (error) {
    showStatus(getApiErrorMessage(error, t('library.restoreFailed')), 'danger')
  } finally {
    binBusy.value = false
  }
}

async function emptyBin() {
  binBusy.value = true
  try {
    const response = await axios.post(`${apiBase}/library/bin/empty`)
    showStatus(t('library.binEmptied', { count: response.data.removed || 0 }))
    confirmEmptyBin.value = false
    await loadBin()
  } catch (error) {
    showStatus(getApiErrorMessage(error, t('library.emptyFailed')), 'danger')
  } finally {
    binBusy.value = false
  }
}

function binExpiry(item: BinItem): string {
  const days = daysUntil(item.expires_at, Date.now() / 1000)
  if (days === null) return t('library.binKept')
  return t('library.binExpires', { count: days })
}

const detailFields = computed(() => {
  const item = detail.value
  if (!item) return []
  const camera = [item.make, item.model].filter(Boolean).join(' ')
  const fields: { key: string; label: string; value: string }[] = [
    { key: 'date', label: t('library.info.date'), value: formatDate(item.exif_datetime) },
    {
      key: 'dimensions',
      label: t('library.info.dimensions'),
      value: item.width && item.height ? `${item.width} x ${item.height}` : ''
    },
    { key: 'duration', label: t('library.info.duration'), value: formatDuration(item.duration) },
    { key: 'size', label: t('library.info.fileSize'), value: formatFileSize(item.file_size) },
    { key: 'camera', label: t('library.info.camera'), value: camera },
    { key: 'location', label: t('library.info.location'), value: item.location || '' },
    {
      key: 'shown',
      label: t('library.info.timesShown'),
      value: String(item.displayed_count ?? 0)
    },
    {
      key: 'lastShown',
      label: t('library.info.lastShown'),
      value: item.last_displayed ? formatDate(item.last_displayed) : t('library.info.never')
    },
    { key: 'folder', label: t('library.info.folder'), value: folderOf(item.filepath) }
  ]
  return fields.filter(field => field.value !== '')
})

watch(tab, value => {
  stopSelecting()
  statusMessage.value = ''
  if (value === 'bin') {
    void loadBin()
  } else {
    void loadItems(true)
  }
})

onMounted(() => {
  void loadItems(true)
  void loadBin()
})
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
    <PageHeader :title="t('library.title')" :description="t('library.description')" />

    <div class="flex flex-wrap items-center justify-between gap-3">
      <div
        class="inline-flex flex-wrap rounded-lg border border-gray-200 bg-white p-1 dark:border-gray-700 dark:bg-gray-800"
        role="tablist"
      >
        <button
          v-for="option in tabs"
          :key="option.key"
          type="button"
          role="tab"
          :aria-selected="tab === option.key"
          class="rounded-md px-3 py-1.5 text-sm font-medium"
          :class="
            tab === option.key
              ? 'bg-blue-600 text-white'
              : 'text-gray-700 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-700'
          "
          @click="tab = option.key"
        >
          {{ option.label }}
          <span class="ml-1 opacity-75">{{ option.count }}</span>
        </button>
      </div>

      <div v-if="tab !== 'bin'" class="flex items-center gap-2">
        <template v-if="selecting">
          <button
            type="button"
            class="rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            @click="stopSelecting"
          >
            {{ t('library.cancel') }}
          </button>
          <a
            v-if="selected.size > 0"
            :href="selectedDownloadUrl"
            download
            class="inline-flex items-center rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          >
            <ArrowDownTrayIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.downloadSelected', { count: selected.size }) }}
          </a>
          <span
            v-else
            class="inline-flex cursor-not-allowed items-center rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 opacity-50 dark:border-gray-600 dark:text-gray-200"
            aria-disabled="true"
          >
            <ArrowDownTrayIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.downloadSelected', { count: 0 }) }}
          </span>
          <span class="mx-1 h-6 w-px bg-gray-300 dark:bg-gray-600" aria-hidden="true"></span>
          <button
            type="button"
            class="inline-flex items-center rounded-md bg-red-600 px-3 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="selected.size === 0"
            @click="askDelete([...selected])"
          >
            <TrashIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.deleteSelected', { count: selected.size }) }}
          </button>
        </template>
        <button
          v-else
          type="button"
          class="rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          :disabled="items.length === 0"
          @click="startSelecting"
        >
          {{ t('library.select') }}
        </button>
      </div>
    </div>

    <StatusBanner v-if="statusMessage" :tone="statusTone" :message="statusMessage" />
    <StatusBanner v-if="loadError" tone="danger" :message="loadError" />

    <!-- Photos and videos -->
    <template v-if="tab !== 'bin'">
      <EmptyState v-if="!loading && items.length === 0" :title="t('library.empty')" />
      <ul v-else class="grid grid-cols-3 gap-1.5 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6">
        <li v-for="item in items" :key="item.id">
          <button
            type="button"
            class="relative block aspect-square w-full overflow-hidden rounded-md bg-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500 dark:bg-gray-800"
            :class="selecting && selected.has(item.id) ? 'ring-4 ring-blue-500' : ''"
            :aria-pressed="selecting ? selected.has(item.id) : undefined"
            :aria-label="item.filename"
            @click="openItem(item)"
          >
            <img
              v-if="!brokenThumbnails.has(`item-${item.id}`)"
              :src="thumbnailUrl(item.id, GRID_THUMBNAIL)"
              :alt="item.filename"
              loading="lazy"
              class="h-full w-full object-cover"
              @error="markBroken(`item-${item.id}`)"
            />
            <span v-else class="flex h-full w-full items-center justify-center text-gray-400">
              <FilmIcon v-if="item.media_type === 'video'" class="h-8 w-8" />
              <PhotoIcon v-else class="h-8 w-8" />
            </span>
            <span
              v-if="item.media_type === 'video'"
              class="absolute bottom-1 right-1 inline-flex items-center rounded bg-black/70 px-1.5 py-0.5 text-xs font-medium text-white"
            >
              <FilmIcon class="mr-1 h-3 w-3" />
              {{ formatDuration(item.duration) }}
            </span>
            <span
              v-if="selecting"
              class="absolute left-1 top-1 rounded-full"
              :class="
                selected.has(item.id) ? 'bg-blue-600 text-white' : 'bg-white/80 text-gray-500'
              "
            >
              <CheckCircleIcon class="h-6 w-6" />
            </span>
          </button>
        </li>
      </ul>
      <div v-if="hasMore" class="flex justify-center">
        <button
          type="button"
          class="rounded-md border border-gray-300 px-4 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          :disabled="loading"
          @click="loadItems(false)"
        >
          {{ t('library.loadMore', { shown: items.length, total }) }}
        </button>
      </div>
    </template>

    <!-- Recycle bin -->
    <Panel v-else padded>
      <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
        <p class="text-sm text-gray-600 dark:text-gray-300">
          {{ t('library.binHelp', { days: binRetentionDays }) }}
        </p>
        <button
          v-if="binItems.length > 0"
          type="button"
          class="inline-flex items-center rounded-md border border-red-300 px-3 py-2 text-sm font-semibold text-red-700 hover:bg-red-50 disabled:opacity-50 dark:border-red-500/40 dark:text-red-300 dark:hover:bg-red-500/10"
          :disabled="binBusy"
          @click="confirmEmptyBin = true"
        >
          <TrashIcon class="mr-1.5 h-4 w-4" />
          {{ t('library.emptyBin') }}
        </button>
      </div>
      <EmptyState v-if="binItems.length === 0" :title="t('library.binEmpty')" />
      <ul v-else class="divide-y divide-gray-200 dark:divide-gray-700">
        <li v-for="item in binItems" :key="item.name" class="flex items-center gap-3 py-3">
          <span
            class="flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded bg-gray-100 text-gray-400 dark:bg-gray-800"
          >
            <img
              v-if="item.media_type === 'image' && !brokenThumbnails.has(`bin-${item.name}`)"
              :src="binThumbnailUrl(item.name)"
              :alt="item.name"
              loading="lazy"
              class="h-full w-full object-cover"
              @error="markBroken(`bin-${item.name}`)"
            />
            <FilmIcon v-else-if="item.media_type === 'video'" class="h-6 w-6" />
            <PhotoIcon v-else class="h-6 w-6" />
          </span>
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-gray-900 dark:text-gray-100">
              {{ item.name }}
            </p>
            <p class="text-xs text-gray-500 dark:text-gray-400">
              {{ t('library.binDeletedOn', { date: formatDate(item.deleted_at) }) }}
              - {{ binExpiry(item) }}
            </p>
          </div>
          <button
            type="button"
            class="inline-flex shrink-0 items-center rounded-md border border-gray-300 px-3 py-1.5 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="binBusy"
            @click="restore([item.name])"
          >
            <ArrowUturnLeftIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.restore') }}
          </button>
        </li>
      </ul>
    </Panel>

    <!-- One item -->
    <AppSheet
      :open="detailOpen"
      :title="t('library.info.title')"
      :description="detail?.filename"
      @close="detailOpen = false"
    >
      <div v-if="detail" class="space-y-5">
        <video
          v-if="detail.media_type === 'video'"
          :key="detail.id"
          :src="fileUrl(detail.id)"
          :poster="thumbnailUrl(detail.id, PREVIEW_THUMBNAIL)"
          controls
          playsinline
          preload="metadata"
          class="w-full rounded-lg bg-black"
        ></video>
        <img
          v-else
          :key="detail.id"
          :src="thumbnailUrl(detail.id, PREVIEW_THUMBNAIL)"
          :alt="detail.filename"
          class="w-full rounded-lg bg-gray-100 object-contain dark:bg-gray-800"
        />
        <dl
          class="divide-y divide-gray-100 rounded-lg border border-gray-200 dark:divide-gray-700 dark:border-gray-700"
        >
          <div
            v-for="field in detailFields"
            :key="field.key"
            class="grid grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)] gap-3 px-3 py-2.5 text-sm"
          >
            <dt class="text-gray-500 dark:text-gray-400">{{ field.label }}</dt>
            <dd
              class="break-words text-right font-medium text-gray-900 dark:text-gray-100"
              :title="field.value"
            >
              {{ field.value }}
            </dd>
          </div>
        </dl>
        <div class="flex flex-wrap gap-2">
          <a
            :href="downloadUrl(detail.id)"
            :download="detail.filename"
            class="inline-flex items-center rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          >
            <ArrowDownTrayIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.download') }}
          </a>
          <a
            :href="fileUrl(detail.id)"
            target="_blank"
            rel="noopener"
            class="rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
          >
            {{ t('library.openOriginal') }}
          </a>
        </div>
        <!-- Delete sits apart from the other actions so it is not hit by mistake. -->
        <div class="border-t border-gray-200 pt-4 dark:border-gray-700">
          <button
            type="button"
            class="inline-flex items-center rounded-md bg-red-600 px-3 py-2 text-sm font-semibold text-white hover:bg-red-500"
            @click="askDelete([detail.id])"
          >
            <TrashIcon class="mr-1.5 h-4 w-4" />
            {{ t('library.delete') }}
          </button>
        </div>
      </div>
    </AppSheet>

    <AppDialog
      :open="confirmDeleteIds.length > 0"
      :title="t('library.confirmDeleteTitle', { count: confirmDeleteIds.length })"
      :description="t('library.confirmDeleteBody', { days: binRetentionDays })"
      max-width="sm"
      @close="confirmDeleteIds = []"
    >
      <template #footer>
        <div class="flex justify-end gap-2">
          <button
            type="button"
            class="rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="deleting"
            @click="confirmDeleteIds = []"
          >
            {{ t('library.cancel') }}
          </button>
          <button
            type="button"
            class="rounded-md bg-red-600 px-3 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50"
            :disabled="deleting"
            @click="confirmDelete"
          >
            {{ t('library.moveToBin') }}
          </button>
        </div>
      </template>
    </AppDialog>

    <AppDialog
      :open="confirmEmptyBin"
      :title="t('library.confirmEmptyTitle')"
      :description="t('library.confirmEmptyBody', { count: binItems.length })"
      max-width="sm"
      @close="confirmEmptyBin = false"
    >
      <template #footer>
        <div class="flex justify-end gap-2">
          <button
            type="button"
            class="rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50 dark:border-gray-600 dark:text-gray-200 dark:hover:bg-gray-700"
            :disabled="binBusy"
            @click="confirmEmptyBin = false"
          >
            {{ t('library.cancel') }}
          </button>
          <button
            type="button"
            class="rounded-md bg-red-600 px-3 py-2 text-sm font-semibold text-white hover:bg-red-500 disabled:opacity-50"
            :disabled="binBusy"
            @click="emptyBin"
          >
            {{ t('library.emptyBinForGood') }}
          </button>
        </div>
      </template>
    </AppDialog>
  </div>
</template>

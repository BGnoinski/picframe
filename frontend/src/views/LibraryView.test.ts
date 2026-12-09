import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import axios from 'axios'
import en from '../locales/en.json'
import LibraryView from './LibraryView.vue'

vi.mock('axios', () => ({
  default: { get: vi.fn(), post: vi.fn(), isAxiosError: () => false }
}))

const item = {
  id: 7,
  filename: 'beach.jpg',
  media_type: 'image',
  exif_datetime: null,
  width: 4000,
  height: 3000,
  duration: null,
  file_size: 1234
}

const get = vi.mocked(axios.get)

function answer(url: string) {
  if (url.endsWith('/library/items')) {
    return { data: { items: [item], total: 1, photo_count: 1, video_count: 0 } }
  }
  if (url.endsWith('/library/bin')) return { data: { items: [], retention_days: 30 } }
  if (url.endsWith(`/library/items/${item.id}`)) {
    return { data: { ...item, filepath: '/pics/beach.jpg', last_modified: null } }
  }
  throw new Error(`unexpected GET ${url}`)
}

let wrapper: VueWrapper | null = null

async function mountView(): Promise<VueWrapper> {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  wrapper = mount(LibraryView, { global: { plugins: [i18n] }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

// The detail sheet and the dialogs are teleported to <body>.
function buttonByText(text: string): HTMLButtonElement {
  const found = [...document.body.querySelectorAll('button')].find(
    b => b.textContent?.trim() === text
  )
  if (!found) throw new Error(`no button "${text}"`)
  return found
}

function downloadLink(): HTMLAnchorElement | undefined {
  return [...document.body.querySelectorAll('a')].find(a => a.textContent?.trim() === 'Download')
}

async function openDetail(view: VueWrapper) {
  await view.find('button[aria-label="beach.jpg"]').trigger('click')
  await flushPromises()
}

describe('LibraryView', () => {
  beforeEach(() => {
    get.mockImplementation(async (url: string) => answer(url))
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
    document.body.innerHTML = ''
    vi.clearAllMocks()
  })

  it('offers a download of the original under its own name', async () => {
    await openDetail(await mountView())

    const link = downloadLink()
    expect(link).toBeDefined()
    expect(link?.getAttribute('href')).toMatch(/\/library\/items\/7\/file\?download=true$/)
    expect(link?.getAttribute('download')).toBe('beach.jpg')
  })

  it('keeps Delete apart from the other actions and asks before deleting', async () => {
    await openDetail(await mountView())

    const del = buttonByText('Delete')
    expect(del.parentElement).not.toBe(downloadLink()?.parentElement)

    del.click()
    await flushPromises()
    expect(buttonByText('Move to recycle bin')).toBeDefined()
    expect(axios.post).not.toHaveBeenCalled()
  })

  it('downloads the selection from beside Cancel', async () => {
    const second = { ...item, id: 8, filename: 'dune.jpg' }
    get.mockImplementation(async (url: string) =>
      url.endsWith('/library/items')
        ? { data: { items: [item, second], total: 2, photo_count: 2, video_count: 0 } }
        : answer(url)
    )
    const view = await mountView()
    buttonByText('Select').click()
    await flushPromises()

    await view.find('button[aria-label="beach.jpg"]').trigger('click')
    const single = view.find('a[download]')
    expect(single.text()).toBe('Download (1)')
    expect(single.attributes('href')).toMatch(/\/library\/items\/7\/file\?download=true$/)

    await view.find('button[aria-label="dune.jpg"]').trigger('click')
    const several = view.find('a[download]')
    expect(several.text()).toBe('Download (2)')
    expect(several.attributes('href')).toMatch(/\/library\/download\?ids=7&ids=8$/)
  })

  it('draws Cancel as an outlined button while selecting', async () => {
    await mountView()
    buttonByText('Select').click()
    await flushPromises()

    expect(buttonByText('Cancel').className).toContain('border')
  })
})

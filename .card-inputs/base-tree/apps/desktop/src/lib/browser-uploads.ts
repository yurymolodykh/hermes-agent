import type { HermesApiRequest, HermesSelectPathsOptions, HermesStagedUpload } from '@/global'
import { blobToDataUrl } from '@/lib/base64'
import {
  type BrowserBootstrap,
  BackendUnavailableError,
  browserFetch,
  endpointUrl
} from '@/lib/browser-transport'

const STAGED_UPLOAD_CACHE_LIMIT = 256

/** The largest file the browser stages on the host. Mirrors WEBAPP_ATTACHMENT_MAX_BYTES
 *  (hermes_constants.py), the cap on both the upload and the read-back. */
export const BROWSER_UPLOAD_MAX_BYTES = 128 * 1024 * 1024

/** The largest image the browser sends. Deliberately unchanged by the 128 MiB file cap: the
 *  image path is a separate contract (/api/chat/image-upload stores at most 25 MiB decoded and
 *  images are re-read for the message body), so an over-cap image is refused at the paste with
 *  the limit named rather than uploaded and then refused by the server. */
export const BROWSER_IMAGE_MAX_BYTES = 16 * 1024 * 1024

const IMAGE_MIME_BY_EXTENSION: Record<string, string> = {
  '.bmp': 'image/bmp',
  '.gif': 'image/gif',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.png': 'image/png',
  '.tif': 'image/tiff',
  '.tiff': 'image/tiff',
  '.webp': 'image/webp'
}

// Image types the composer attaches but the browser cannot stage: /api/chat/image-upload
// takes only the raster formats it can sniff, and the send reads an image chip
// back from that host path. A blob: URL here would become a chip whose Send fails.
const UNSENDABLE_IMAGE_EXTENSIONS = new Set(['.ico', '.svg'])

export const IMAGE_EXTENSION_BY_MIME: Record<string, string> = Object.fromEntries(
  Object.entries(IMAGE_MIME_BY_EXTENSION).map(([extension, mime]) => [mime, extension])
)

function normalizedExtension(value: string): string {
  const clean = String(value || '').trim().toLowerCase()

  if (!clean) {return ''}

  return clean.startsWith('.') ? clean : `.${clean}`
}

// Chips retain their own descriptors. Bound the string-path compatibility
// caches without consuming lookups shared by multiple attachment occurrences.
function rememberBounded<K, V>(cache: Map<K, V>, key: K, value: V): void {
  cache.set(key, value)

  if (cache.size > STAGED_UPLOAD_CACHE_LIMIT) {
    const oldest = cache.keys().next().value

    if (oldest !== undefined) {
      cache.delete(oldest)
    }
  }
}

// Keep HTML as inert attribute data until the external loader sends it to the preview
// route. A blob/srcdoc would inherit the app CSP; a data URL hits Chromium's 2 MiB
// navigation limit. The preview's inner srcdoc needs an explicit base for #anchors.
// Insert it inside the authored head (or after the doctype) to retain attributes and mode.
const SRCDOC_BASE = '<base href="about:srcdoc">'
const LEADING_DOCTYPE = /^\s*<!doctype[^>]*>/i
const BASE_ELEMENT = /<base[\s/>]/i
const START_TAG_REST = String.raw`(?=[\s/>])(?:"[^"]*"|'[^']*'|[^'">])*>`
const HEAD_START = new RegExp(`<head${START_TAG_REST}`, 'i')
const HTML_START = new RegExp(`<html${START_TAG_REST}`, 'i')

function withSrcdocBase(page: string): string {
  if (BASE_ELEMENT.test(page)) {
    return page
  }

  const anchor = HEAD_START.exec(page) ?? HTML_START.exec(page) ?? LEADING_DOCTYPE.exec(page)
  const at = anchor ? anchor.index + anchor[0].length : 0

  return page.slice(0, at) + SRCDOC_BASE + page.slice(at)
}

function sandboxedHtmlBlob(bytes: Uint8Array, assetsBasePath: string): Blob {
  const srcdoc = withSrcdocBase(new TextDecoder('utf-8').decode(bytes))
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')

  const wrapper = [
    '<!doctype html>',
    '<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
    '<style>html,body,iframe{box-sizing:border-box;width:100%;height:100%;margin:0;border:0}</style>',
    '</head><body>',
    `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer" data-preview-html="${srcdoc}" src="${endpointUrl('/assets/webapp-preview.html', assetsBasePath).href}"></iframe>`,
    `<script src="${endpointUrl('/assets/webapp-preview.js', assetsBasePath).href}"></script>`,
    '</body></html>'
  ].join('')

  return new Blob([wrapper], { type: 'text/html;charset=utf-8' })
}

interface StageResponse {
  detail?: unknown
  path?: string
  staged_upload?: HermesStagedUpload
}

/** A proxy's own error page (nginx's 413, a 502/504) is HTML, not the server's JSON. */
function stageResponse(text: string): StageResponse {
  try {
    const value: unknown = JSON.parse(text)

    return value && typeof value === 'object' ? (value as StageResponse) : {}
  } catch {
    return {}
  }
}

function uploadFailure(status: number, detail: unknown): string {
  if (typeof detail === 'string' && detail) {return detail}

  return status === 413
    ? 'File upload failed (413): the file is larger than the server or a proxy in front of it accepts'
    : `File upload failed (${status})`
}

type OnStaged = (path: string, name: string, staged?: HermesStagedUpload) => void

async function stageBrowserFile(
  bootstrap: BrowserBootstrap,
  file: File,
  profile: null | string,
  onStaged: OnStaged
): Promise<string> {
  // The server refuses a larger file anyway, with a 413 that doesn't name the limit: say it here.
  // The reason leaves out the name, which a drop warning adds: a long name would push the reason
  // past readableError's length cap and lose the limit.
  if (file.size > BROWSER_UPLOAD_MAX_BYTES) {
    throw new Error(
      `The file is larger than ${BROWSER_UPLOAD_MAX_BYTES / (1024 * 1024)} MiB, the largest file the browser can attach.`
    )
  }

  const form = new FormData()
  form.append('file', file, file.name || 'attachment')

  let answer: Awaited<ReturnType<typeof browserFetch>>

  try {
    answer = await browserFetch(bootstrap, {
      body: form,
      method: 'POST',
      path: '/api/chat/file-upload',
      profile
    })
  } catch (error) {
    // The transport reports any 5xx as an outage before this route can read the body. An upload is
    // not a gateway boot: a proxy's 502 must reach the user as "File upload failed (502)", not as
    // the proxy's raw HTML error page.
    // Only a momentary outage is reported as a failed upload. A starting gateway keeps its
    // BackendUnavailableError so the boot wait above still sees `kind: 'starting'`, and the
    // server's own reason (a JSON `detail`) survives the trip through the transport message.
    if (error instanceof BackendUnavailableError && error.kind === 'outage') {
      throw new Error(uploadFailure(error.status, stageResponse(error.message.replace(/^\d+:\s*/, '')).detail))
    }

    throw error
  }

  const { response, text } = answer

  const payload = stageResponse(text)

  if (!response.ok || !payload.path) {
    throw new Error(uploadFailure(response.status, payload.detail))
  }

  onStaged(payload.path, file.name, payload.staged_upload)

  return payload.path
}

function selectBrowserFiles(
  bootstrap: BrowserBootstrap,
  options: HermesSelectPathsOptions | undefined,
  fallbackProfile: null | string,
  onStaged: OnStaged
): Promise<string[]> {
  if (options?.directories) {return Promise.resolve([])}

  return new Promise<string[]>((resolve, reject) => {
    const input = document.createElement('input')
    input.type = 'file'
    input.multiple = Boolean(options?.multiple)
    input.style.display = 'none'

    const extensions = (options?.filters || []).flatMap(filter => filter.extensions || [])

    if (extensions.length) {
      input.accept = extensions.map(extension => `.${extension.replace(/^\./, '')}`).join(',')
    }

    const finish = () => input.remove()
    input.addEventListener(
      'cancel',
      () => {
        finish()
        resolve([])
      },
      { once: true }
    )
    input.addEventListener(
      'change',
      () => {
        const files = Array.from(input.files || [])
        finish()

        const profile = options?.profile?.trim() || fallbackProfile || null

        void Promise.all(files.map(file => stageBrowserFile(bootstrap, file, profile, onStaged))).then(resolve, reject)
      },
      { once: true }
    )
    document.body.append(input)
    input.click()
  })
}

interface BrowserUploadsOptions {
  api: <T>(request: HermesApiRequest) => Promise<T>
  bootstrap: BrowserBootstrap
  /** The serving gateway's base path. The preview wrapper runs on this origin, so its own scripts
   *  come from here even when *bootstrap* is a relayed gateway's. */
  assetsBasePath: string
  currentProfile: () => string | null
  /** Blob URLs handed to the page; the installer revokes them on unload. */
  objectUrls: Set<string>
  /** Only sandbox-wrapped HTML is eligible for the preview opener. */
  previewUrls: Set<string>
}

/** Browser bytes become server-side files the agent can read: images, drops, pastes, picks. */
export function createBrowserUploadsBridge({
  api,
  bootstrap,
  assetsBasePath,
  currentProfile,
  objectUrls,
  previewUrls
}: BrowserUploadsOptions): Pick<
  Window['hermesDesktop'],
  'getStagedFileDisplayName' | 'getStagedFileForAttach' | 'saveImageBuffer' | 'savePastedText' | 'selectPaths' | 'stageFileForAttach'
> {
  const displayNames = new Map<string, string>()
  const stagedUploads = new Map<string, HermesStagedUpload>()

  const rememberStaged: OnStaged = (path, name, staged) => {
    // Keep the existing string-path bridge for pickers and drops. Composer chips
    // carry this small source descriptor so draft cloning and retries retain it.
    if (staged?.path === path) {
      rememberBounded(stagedUploads, path, staged)
    }

    rememberBounded(displayNames, path, name)
  }

  const saveBuffer = async (data: ArrayBuffer | Uint8Array, ext: string) => {
    const source = data instanceof Uint8Array ? data : new Uint8Array(data)
    const bytes = new Uint8Array(source.byteLength)
    bytes.set(source)

    const extension = normalizedExtension(ext)
    const imageMime = IMAGE_MIME_BY_EXTENSION[extension]

    if (UNSENDABLE_IMAGE_EXTENSIONS.has(extension)) {
      throw new Error("SVG and ICO images can't be attached in the browser. Attach a PNG, JPEG, GIF, WebP or BMP instead.")
    }

    // Images carry their own cap (BROWSER_IMAGE_MAX_BYTES); the file cap above is 8x larger and
    // must not loosen it. Refuse an over-cap image here, before it shows as attached.
    if (imageMime && bytes.byteLength > BROWSER_IMAGE_MAX_BYTES) {
      throw new Error(
        `The image is larger than ${BROWSER_IMAGE_MAX_BYTES / (1024 * 1024)} MiB, the largest image the browser can send.`
      )
    }

    if (imageMime) {
      // Route by the profile active at the paste, not after the encode.
      const profile = currentProfile()
      const dataUrl = await blobToDataUrl(new Blob([bytes], { type: imageMime }))

      const uploaded = await api<{ path?: string }>({
        body: {
          data_url: dataUrl,
          filename: `desktop-upload${extension}`
        },
        method: 'POST',
        path: '/api/chat/image-upload',
        profile
      })

      return uploaded.path || ''
    }

    const isHtml = extension === '.htm' || extension === '.html'

    const blob = isHtml
      ? sandboxedHtmlBlob(bytes, assetsBasePath)
      : new Blob([bytes.buffer], { type: 'application/octet-stream' })

    const url = URL.createObjectURL(blob)
    objectUrls.add(url)

    if (isHtml) { previewUrls.add(url) }

    return url
  }

  return {
    getStagedFileDisplayName: (path: string) => displayNames.get(path),
    getStagedFileForAttach: (path: string) => stagedUploads.get(path),
    saveImageBuffer: saveBuffer,
    savePastedText: (text: string) => stageBrowserFile(
      bootstrap, new File([text], 'pasted.txt', { type: 'text/plain' }), currentProfile(), rememberStaged
    ),
    selectPaths: options => selectBrowserFiles(bootstrap, options, currentProfile(), rememberStaged),
    stageFileForAttach: (file: File) => stageBrowserFile(bootstrap, file, currentProfile(), rememberStaged)
  }
}

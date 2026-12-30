import { useCallback, useEffect, useRef, useState } from 'react'

import { FileManager, type FileManagerFile } from '@cubone/react-file-manager'
import '@cubone/react-file-manager/dist/style.css'

import { mergeListing, previewBlockedByContent, previewBlockedBySize } from '../utils/browsePreview'

import './BrowsePage.css'

type BrowseResponse = {
  files: FileManagerFile[]
  error?: string
}

function fileUrl(file: FileManagerFile) {
  const separator = file.path.lastIndexOf('/')
  const directory = file.path.slice(1, separator) || '.'
  return `../download?path=${encodeURIComponent(directory)}&file=${encodeURIComponent(file.name)}`
}

type Preview = { text: string } | { notice: string }

/** Preview a text file, or offer a download when it is too large or binary. */
export function FilePreview({ file }: { file: FileManagerFile }) {
  const blocked = previewBlockedBySize(file.size)
  const [preview, setPreview] = useState<Preview>({ text: 'Loading preview…' })

  useEffect(() => {
    if (blocked) return
    const controller = new AbortController()
    fetch(fileUrl(file), { signal: controller.signal })
      .then(async (response): Promise<Preview> => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        // The listing's size goes stale while a log grows, so check what the server is sending too.
        const tooLarge = previewBlockedBySize(Number(response.headers.get('content-length')) || undefined)
        if (tooLarge) {
          void response.body?.cancel()
          return { notice: tooLarge }
        }
        // Measure the raw bytes: decoding first turns each invalid byte into a 3-byte U+FFFD and overstates the size.
        const bytes = new Uint8Array(await response.arrayBuffer())
        const notice = previewBlockedByContent(bytes)
        return notice ? { notice } : { text: new TextDecoder().decode(bytes) }
      })
      .then((next) => { if (!controller.signal.aborted) setPreview(next) })
      .catch((reason) => { if (!controller.signal.aborted) setPreview({ text: `Preview unavailable: ${reason instanceof Error ? reason.message : String(reason)}` }) })
    return () => controller.abort()
  }, [file, blocked])

  const notice = blocked ?? ('notice' in preview ? preview.notice : null)
  if (notice) {
    return (
      <div className="browse-file-preview browse-file-notice">
        <p>{notice}</p>
        <a href={fileUrl(file)} download={file.name}>Download {file.name}</a>
      </div>
    )
  }
  return <pre className="browse-file-preview" tabIndex={0} role="region" aria-label="File preview">{'text' in preview ? preview.text : ''}</pre>
}

/** Browse and download files from Predbat's working directory. */
export default function BrowsePage() {
  const [files, setFiles] = useState<FileManagerFile[]>([])
  const [currentFolder, setCurrentFolder] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const managerRef = useRef<HTMLDivElement>(null)

  // The library puts a second <main> inside ours, and its folder list scrolls without being able to take focus.
  useEffect(() => {
    const manager = managerRef.current
    if (!manager) return
    const tidy = () => {
      manager.querySelector('main')?.setAttribute('role', 'presentation')
      const folders = manager.querySelector('.sb-folders-list')
      if (folders?.hasAttribute('tabindex') !== false) return
      folders.setAttribute('tabindex', '0')
      folders.setAttribute('role', 'region')
      folders.setAttribute('aria-label', 'Folders')
    }
    tidy()
    // The folder list is built again each time it is opened
    const observer = new MutationObserver(tidy)
    observer.observe(manager, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [])

  const loadFolder = useCallback(async (path = '') => {
    setLoading(true)
    try {
      const response = await fetch(`../api/browse?path=${encodeURIComponent(path.replace(/^\//, ''))}`, { cache: 'no-store' })
      const data = await response.json() as BrowseResponse
      if (!response.ok) throw new Error(data.error ?? `HTTP ${response.status}`)
      setFiles((current) => mergeListing(current, path, data.files))
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to browse files')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    loadFolder()
  }, [loadFolder])

  function download(selectedFiles: FileManagerFile[]) {
    selectedFiles.filter((file) => !file.isDirectory).forEach((file) => {
      const link = document.createElement('a')
      link.href = fileUrl(file)
      link.download = file.name
      link.click()
    })
  }

  function changeFolder(path: string) {
    setCurrentFolder(path)
    loadFolder(path)
  }

  return (
    <section className="browse-page">
      <header className="browse-page-header">
        <div>
          <h1>Browse</h1>
          <p>View and download files from Predbat's working directory.</p>
        </div>
      </header>

      {error && <div className="browse-page-error" role="alert">Unable to load files: {error}</div>}

      <div ref={managerRef} className="browse-manager">
      <FileManager
        files={files}
        isLoading={loading}
        layout="list"
        height="auto"
        primaryColor="#3b82f6"
        fontFamily="inherit"
        className="browse-file-manager"
        collapsibleNav
        defaultNavExpanded={!window.matchMedia('(max-width: 680px)').matches}
        enableFilePreview
        filePreviewComponent={(file) => <FilePreview key={file.path} file={file} />}
        onFolderChange={changeFolder}
        onRefresh={() => loadFolder(currentFolder)}
        onDownload={download}
        permissions={{ create: false, upload: false, move: false, copy: false, rename: false, delete: false, download: true }}
      />
      </div>
    </section>
  )
}

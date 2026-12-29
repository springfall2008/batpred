import { useEffect, useState } from 'react'

import Modal from './Modal'

import './PlanImageDialog.css'

type PlanImageDialogProps = {
  /** The plan table's card. */
  getCard: () => HTMLElement | null | undefined
  fileName: string
  onClose: () => void
}

/** Make an image of the whole plan table and offer to copy or save it. */
export default function PlanImageDialog({ getCard, fileName, onClose }: PlanImageDialogProps) {
  const [image, setImage] = useState<{ blob: Blob; url: string } | null>(null)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  // Browsers offer this only over HTTPS or on localhost
  const canCopy = typeof ClipboardItem !== 'undefined' && Boolean(navigator.clipboard?.write)

  useEffect(() => {
    let active = true
    let url = ''
    // Let the message below appear first, as making the image keeps the browser busy
    const timer = setTimeout(async () => {
      try {
        const { planImage } = await import('../utils/planImage')
        const card = getCard()
        if (!active || !card) return
        const blob = await planImage(card)
        if (!active) return
        url = URL.createObjectURL(blob)
        setImage({ blob, url })
      } catch (reason) {
        if (active) setError(`Unable to create the image: ${reason instanceof Error ? reason.message : 'Unknown error'}`)
      }
    }, 50)
    return () => {
      active = false
      clearTimeout(timer)
      URL.revokeObjectURL(url)
    }
    // Once per opening: a plan refresh must not swap the image being looked at
  }, [])

  async function copy() {
    if (!image) return
    setError('')
    try {
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': image.blob })])
      setCopied(true)
    } catch {
      setCopied(false)
      setError('The browser did not allow copying. Save the image instead.')
    }
  }

  return (
    <Modal
      title="Plan image"
      wide
      onClose={onClose}
      footer={image && (
        <>
          {error && <span className="plan-image-error" role="alert">{error}</span>}
          {canCopy && <button type="button" onClick={() => void copy()}>{copied ? 'Copied' : 'Copy image'}</button>}
          <button type="button" className="is-primary" onClick={() => {
            const link = document.createElement('a')
            link.href = image.url
            link.download = fileName
            link.click()
          }}>Save image</button>
        </>
      )}
    >
      <div className="plan-image" role="status">
        {!image && !error && <p>Creating image…</p>}
        {image && <span className="visually-hidden">{copied ? 'Image copied' : 'Image ready'}</span>}
        {image && <p className="plan-image-touch">You can also press and hold the image to save or share it.</p>}
      </div>
      {error && !image && <div className="config-message is-error" role="alert">{error}</div>}
      {image && <img className="plan-image-preview" src={image.url} alt="The whole Detailed Plan table" />}
    </Modal>
  )
}

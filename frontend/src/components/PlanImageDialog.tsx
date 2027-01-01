import { useEffect, useState } from 'react'

import { Choice } from './DisplayOptions'
import Modal from './Modal'

import './PlanImageDialog.css'

const HOURS = ['12', '24', '48'] as const

type PlanImageDialogProps = {
  /** The plan table's card. */
  getCard: () => HTMLElement | null | undefined
  /** The start of every slot in the plan. */
  times: string[]
  fileName: string
  onClose: () => void
}

/** Make an image of the plan table and offer to copy or save it. */
export default function PlanImageDialog({ getCard, times, fileName, onClose }: PlanImageDialogProps) {
  const [hours, setHours] = useState<typeof HOURS[number]>('24')
  const [image, setImage] = useState<{ blob: Blob; url: string } | null>(null)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  // Browsers offer this only over HTTPS or on localhost
  const canCopy = typeof ClipboardItem !== 'undefined' && Boolean(navigator.clipboard?.write)

  const slotsIn = (length: string) => times.filter((time) => Date.parse(time) < Date.parse(times[0]) + Number(length) * 3_600_000).length
  // A longer choice is no use when a shorter one already holds the whole plan
  const choices = HOURS.filter((_, index) => index === 0 || slotsIn(HOURS[index - 1]) < times.length)

  useEffect(() => {
    let active = true
    let url = ''
    // Let the message below appear first, as making the image keeps the browser busy
    const timer = setTimeout(async () => {
      try {
        const { planImage } = await import('../utils/planImage')
        const card = getCard()
        if (!active || !card) return
        const blob = await planImage(card, slotsIn(hours))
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
    // Not on a plan refresh, which must not swap the image being looked at
  }, [hours])

  function chooseHours(next: typeof hours) {
    if (next === hours) return
    setImage(null)
    setError('')
    setCopied(false)
    setHours(next)
  }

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
      {choices.length > 1 && <Choice label="Hours to include" value={hours} options={choices.map((length) => [length, length] as const)} onChange={chooseHours} />}
      <div className="plan-image" role="status">
        {!image && !error && <p>Creating image…</p>}
        {image && <span className="visually-hidden">{copied ? 'Image copied' : 'Image ready'}</span>}
        {image && <p className="plan-image-touch">You can also press and hold the image to save or share it.</p>}
      </div>
      {error && !image && <div className="config-message is-error" role="alert">{error}</div>}
      {image && <img className="plan-image-preview" src={image.url} alt="The Detailed Plan table" />}
    </Modal>
  )
}

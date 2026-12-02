/**
 * Motion drag surface for the deck card.
 *
 * `dragListener={false}` + `useDragControls` means dragging starts **only** from
 * `data-testid="deck-grip"`: dragging anywhere else (selecting a quote, zooming
 * the figure, scrolling the evidence list) can never move the card. The gesture
 * is classified on drag end by `classifySwipe`, so a slow 20 px nudge and a
 * diagonal flick both do nothing.
 */
import { useState, type ReactNode } from 'react'
import { motion, useDragControls } from 'motion/react'
import { t, useLang } from '../i18n'

export function SwipeCard({
  onSwipe,
  disabled = false,
  children,
}: {
  onSwipe: (offset: { x: number; y: number }) => void
  disabled?: boolean
  children: ReactNode
}) {
  useLang() // re-render on language change
  const controls = useDragControls()
  const [dragging, setDragging] = useState(false)

  return (
    <motion.div
      className="deck-swipe"
      data-testid="deck-card-motion"
      data-dragging={dragging ? 'true' : 'false'}
      drag
      dragListener={false}
      dragControls={controls}
      dragSnapToOrigin
      dragElastic={0.12}
      onDragStart={() => setDragging(true)}
      onDragEnd={(_event, info) => {
        setDragging(false)
        onSwipe({ x: info.offset.x, y: info.offset.y })
      }}
    >
      <button
        type="button"
        className="deck-grip"
        data-testid="deck-grip"
        aria-label={t('Drag handle: drag right to verify, left to open the abnormality menu, up to skip')}
        title={t('Drag right = verify · left = abnormality menu · up = skip')}
        disabled={disabled}
        onPointerDown={(event) => {
          if (!disabled) controls.start(event)
        }}
      />
      {children}
    </motion.div>
  )
}

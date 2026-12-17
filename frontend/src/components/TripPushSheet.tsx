import { useState } from 'react'
import { ArrowRight, Bell, Share } from 'lucide-react'

// The one-time card on the first Go, before Maps opens (web push, push.ts).
//
//  - ask: "Warn me in Maps?" in EhParkLeh's own words. Only Turn on warnings
//    brings up the phone's own dialog; then the directions open as usual.
//    Not now opens them straight away. Either way it never asks again.
//  - home-screen: an iPhone in a Safari tab cannot get notifications, so the
//    card says how to add EhParkLeh to the Home Screen instead.
//
// The trip has already started behind the card: whatever the driver taps, the
// in-page Trip panel works as before.

export interface FirstGoCard {
  kind: 'ask' | 'home-screen'
  /** The directions the Go link would have opened. */
  href: string
  title: string
}

interface Props {
  card: FirstGoCard
  /** Ask the phone for notifications. True when allowed. */
  onEnable: () => Promise<boolean>
  onClose: () => void
}

const primary =
  'flex min-h-12 w-full items-center justify-center gap-2 rounded-[12px] bg-primary px-4 font-display text-[16px] font-extrabold text-primary-foreground transition-colors hover:bg-kaya-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-70'
const quiet =
  'flex min-h-11 w-full items-center justify-center rounded-[12px] px-4 text-[15px] font-bold text-link transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

export function TripPushSheet({ card, onEnable, onClose }: Props) {
  // After the phone's dialog, the browser may refuse to open the directions by
  // itself: then one large button does it.
  const [step, setStep] = useState<'ask' | 'asking' | 'open'>('ask')

  const turnOn = async () => {
    setStep('asking')
    await onEnable()
    // Without noopener, so a blocked attempt is told apart by its null.
    let opened: Window | null = null
    try {
      opened = window.open(card.href, '_blank')
    } catch {
      opened = null
    }
    if (!opened) {
      setStep('open')
      return
    }
    try {
      opened.opener = null
    } catch {
      /* already navigated away */
    }
    onClose()
  }

  const heading = card.kind === 'home-screen' ? 'Want a warning while you drive?' : 'Warn me in Maps?'

  return (
    <div
      className="fixed inset-0 z-[2000] flex items-end justify-center bg-black/30 p-3 sm:items-center"
      onClick={(e) => {
        if (e.target === e.currentTarget && step !== 'asking') onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="trip-push-heading"
        data-trip-push-sheet={card.kind}
        className="w-full max-w-sm rounded-2xl bg-card p-4 shadow-[0_6px_24px_rgba(0,0,0,0.25)]"
      >
        <h2 id="trip-push-heading" className="flex items-center gap-2 font-display text-[19px] font-extrabold text-ink">
          {card.kind === 'home-screen' ? (
            <Share className="size-5 text-link" aria-hidden="true" />
          ) : (
            <Bell className="size-5 text-link" aria-hidden="true" />
          )}
          {heading}
        </h2>

        {card.kind === 'home-screen' ? (
          <p className="mt-1.5 text-[14px] leading-snug text-slate-body">
            On iPhone, add EhParkLeh to your Home Screen first: tap <span className="font-bold text-ink">Share</span>,
            then <span className="font-bold text-ink">Add to Home Screen</span>.
          </p>
        ) : (
          <p className="mt-1.5 text-[14px] leading-snug text-slate-body">
            If <span className="font-bold text-ink">{card.title}</span> is likely to be full when you arrive, EhParkLeh
            sends you one notification while you drive. No location tracking.
          </p>
        )}

        <div className="mt-3 flex flex-col gap-1.5">
          {card.kind === 'home-screen' ? (
            <a href={card.href} target="_blank" rel="noopener noreferrer" onClick={onClose} className={primary}>
              Open directions
              <ArrowRight className="size-4" aria-hidden="true" />
            </a>
          ) : step === 'open' ? (
            <a href={card.href} target="_blank" rel="noopener noreferrer" onClick={onClose} className={primary}>
              <span className="truncate">Open directions to {card.title}</span>
              <ArrowRight className="size-4 shrink-0" aria-hidden="true" />
            </a>
          ) : (
            <>
              <button type="button" onClick={() => void turnOn()} disabled={step === 'asking'} className={primary}>
                Turn on warnings
              </button>
              <a href={card.href} target="_blank" rel="noopener noreferrer" onClick={onClose} className={quiet}>
                Not now
              </a>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

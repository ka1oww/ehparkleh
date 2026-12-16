import { useEffect } from 'react'
import { Download, Share, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { markInstallPromptShown, useInstallPrompt } from '@/useInstallPrompt'

// A slim, dismissible banner nudging install. Renders the real Install button
// on Chrome/Android and a manual "Add to Home Screen" hint on iOS Safari.
// Shows nothing once installed, dismissed, or where install isn't possible.
//
// On a phone it is a one-time prompt: pass `once` with whether it was shown on
// an earlier visit (read once per page load), and it appears on one visit only,
// then never again, dismissed or not.
// The desktop rail's quiet footer link. It appears only where the browser can
// actually install the app from a click (Chrome and Edge fire
// beforeinstallprompt), and goes once the app is installed.
export function InstallLink({ className }: { className?: string }) {
  const { installed, canPromptInstall, promptInstall } = useInstallPrompt()
  if (installed || !canPromptInstall) return null
  return (
    <button
      type="button"
      onClick={promptInstall}
      className={cn(
        'inline-flex min-h-10 items-center gap-1.5 rounded-md px-1 text-xs font-semibold text-slate-body transition-colors hover:text-link focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        className,
      )}
    >
      <Download className="size-3.5" aria-hidden="true" />
      Install the app
    </button>
  )
}

export function InstallPrompt({
  once = false,
  shownBefore = false,
  className,
}: {
  once?: boolean
  shownBefore?: boolean
  className?: string
}) {
  const { installed, dismissed, canPromptInstall, showIOSHint, promptInstall, dismiss } =
    useInstallPrompt()
  const visible =
    !installed && !dismissed && (canPromptInstall || showIOSHint) && !(once && shownBefore)

  useEffect(() => {
    if (once && visible) markInstallPromptShown()
  }, [once, visible])

  if (!visible) return null

  return (
    <div className={cn('shrink-0 border-b border-hairline bg-panel px-4 py-2', className)}>
      <div className="mx-auto flex w-full max-w-screen-2xl items-center gap-2 text-sm">
        {canPromptInstall ? (
          <>
            <Download className="size-4 shrink-0 text-link" aria-hidden="true" />
            <span className="min-w-0 flex-1 font-medium text-ink">
              Install EhParkLeh for faster access, even offline.
            </span>
            <button
              type="button"
              onClick={promptInstall}
              className="min-h-11 shrink-0 rounded-full bg-primary px-4 py-1.5 font-display text-sm font-extrabold text-primary-foreground transition-colors hover:bg-kaya-dark"
            >
              Install
            </button>
          </>
        ) : (
          <>
            <Share className="size-4 shrink-0 text-link" aria-hidden="true" />
            <span className="min-w-0 flex-1 font-medium text-ink">
              Install: tap <span className="font-semibold">Share</span>, then{' '}
              <span className="font-semibold">Add to Home Screen</span>.
            </span>
          </>
        )}
        <button
          type="button"
          onClick={dismiss}
          aria-label="Dismiss install prompt"
          className="inline-flex size-11 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}

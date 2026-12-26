import { useLayoutEffect, type RefObject } from 'react'

/** Gives the focus to another element when this one leaves the page with it. Otherwise the keyboard starts again at the top. */
export function useFocusHeir(element: RefObject<HTMLElement | null>, heir: string | undefined) {
  useLayoutEffect(() => () => {
    if (heir && element.current && element.current === document.activeElement) document.querySelector<HTMLElement>(heir)?.focus({ preventScroll: true })
  }, [element, heir])
}

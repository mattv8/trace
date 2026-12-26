import { useEffect, useRef } from 'react'

/** Brings a refusal into view when it comes, and leaves the focus where it is. One that is only shown again, with its `owner`, moves nothing. */
export function useRefusalInView(text: string, owner: string) {
  const refusal = useRef<HTMLParagraphElement>(null)
  const seen = useRef({ text, owner })
  useEffect(() => {
    const isNew = seen.current.owner === owner && seen.current.text !== text
    seen.current = { text, owner }
    if (isNew) refusal.current?.scrollIntoView({ block: 'nearest' })
  }, [text, owner])
  return refusal
}

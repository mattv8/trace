export function openAncestorDetails(target: Element | null): void {
  for (let details = target?.closest<HTMLDetailsElement>('details'); details; details = details.parentElement?.closest<HTMLDetailsElement>('details')) details.open = true
}

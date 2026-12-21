import { Fragment, type ReactNode } from 'react'

export function MetaRow({ items }: { items: ReactNode[] }) {
  return <span className="meta-row">{items.map((item, index) => <Fragment key={index}>
    {index > 0 && <span className="meta-separator" aria-hidden="true" />}
    <span>{item}</span>
  </Fragment>)}</span>
}

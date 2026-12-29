import { LabCoverageSection } from './LabReview'
import type { BenchElement, LabCoverage, LabInfo } from './lab'
import { MetaRow } from './MetaRow'

const fidelityLabels: Record<string, string> = { spice: 'SPICE', analytical: 'Analytical', behavioral: 'Behavioral' }

export function LabCircuitModel({ info, coverage, benchElements = info.bench_elements }: { info: LabInfo; coverage: LabCoverage | undefined; benchElements?: BenchElement[] }) {
  const portOnly = coverage?.port_only
  const ports = [...(portOnly?.items ?? [])].sort((a, b) =>
    Number(b.role === 'unresolved' && b.probed_rails.length > 0) - Number(a.role === 'unresolved' && a.probed_rails.length > 0))
  return <details id="lab-about-model" className="details-panel">
    <summary>About this circuit model</summary>
    <div className="details-panel-body">
    <LabCoverageSection coverage={coverage} />
    {ports.length > 0 && <section id="lab-ports">
      <h2 className="section-title">Ports without device behavior</h2>
      <p>A pin map connects pins to nets. It does not model load current, regulation, clamping or switching.</p>
      <div className="lab-table table-scroll"><table id="lab-ports-table" className="data-table" data-reflow="cards">
        <thead><tr><th>Ref</th><th>Nets</th><th>Role</th><th>Probed rail</th></tr></thead>
        <tbody>{ports.map(item => <tr key={item.ref} data-port-ref={item.ref}>
          <td className="mono">{item.ref}</td><td data-label="Nets" className="mono">{item.nets.join(', ')}</td>
          <td data-label="Role">{item.role === 'boundary' ? <span className="badge" data-status="neutral">Boundary</span> : <span className="badge" data-status="warning">Pin map only</span>}</td>
          <td data-label="Probed rail">{item.probed_rails.length ? item.role === 'unresolved' ? <span className="badge" data-status="warning">Yes, {item.probed_rails.join(', ')}</span> : `Yes, ${item.probed_rails.join(', ')}` : 'No'}</td>
        </tr>)}</tbody>
      </table></div>
    </section>}
    {!!benchElements?.length && <section id="lab-bench-sources">
      <h2 className="section-title">Bench loads and sources</h2>
      <p>Declared by the bench. They do not stand in for the parts above.</p>
      {benchElements.map(el => <div className="record-row" data-bench-source={el.id} key={el.id}>
        <span className="badge" data-status="neutral" data-variant="tag">{el.kind === 'load' ? 'Load' : 'Source'}</span>
        <div><span className="mono">{el.id}</span> — {el.summary}</div><span className="mono muted">{el.net}</span>
      </div>)}
    </section>}
    <section id="lab-models"><h2 className="section-title">Models</h2><div id="lab-models-scroll" className="lab-table table-scroll"><table id="lab-models-table" className="data-table"><thead><tr><th>Ref</th><th>Model</th><th>Fidelity</th><th>Source</th></tr></thead><tbody>{info.models.map((model, index) => <tr data-model-ref={model.ref} key={`${model.ref}-${index}`}><td className="mono lab-model-ref">{model.ref}</td><td className="lab-model-detail">{model.model}{model.private && <> <span className="badge" data-status="neutral" data-variant="tag" title="Private model; not run natively">Private</span></>}{model.verified === false && <> <span className="badge" data-status="warning" data-variant="tag">Unverified</span></>}{(model.mpn || model.footprint) && <div className="muted"><MetaRow items={[...(model.mpn ? [<span className="mono">{model.mpn}</span>] : []), ...(model.footprint ? [model.footprint] : [])]} /></div>}</td><td className="lab-model-fidelity">{model.fidelity === 'unsupported' ? <span className="badge" data-status="neutral">Not modeled</span> : model.fidelity === 'port' ? <span className="badge" data-status="warning">Pin map only</span> : fidelityLabels[model.fidelity] ?? model.fidelity}</td><td className="lab-model-detail">{model.source}</td></tr>)}</tbody></table></div></section>
    <section id="lab-backends"><h2 className="section-title">Backends</h2>{info.backends.map((backend, index) => <div className="record-row lab-backend" data-backend-name={backend.name} key={`${backend.name}-${index}`}><strong>{backend.name}</strong><span><span className="badge" data-status={backend.available ? 'pass' : 'neutral'}>{backend.available ? 'Available' : 'Missing'}</span></span><span className="muted">{backend.detail}{/qemu|renode/i.test(backend.name) && ' Local CLI only.'}{/picsimlab/i.test(backend.name) && ' Discovery only.'}</span></div>)}</section>
    </div>
  </details>
}

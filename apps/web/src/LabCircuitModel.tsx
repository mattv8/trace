import { LabCoverageSection } from './LabReview'
import type { LabCoverage, LabInfo } from './lab'
import { MetaRow } from './MetaRow'

const fidelityLabels: Record<string, string> = { spice: 'SPICE', analytical: 'Analytical', behavioral: 'Behavioral' }

export function LabCircuitModel({ info, coverage }: { info: LabInfo; coverage: LabCoverage | undefined }) {
  return <details id="lab-about-model" className="details-panel">
    <summary>About this circuit model</summary>
    <div className="details-panel-body">
    <LabCoverageSection coverage={coverage} />
    <section id="lab-models"><h2 className="section-title">Models</h2><div id="lab-models-scroll" className="lab-table table-scroll"><table id="lab-models-table" className="data-table"><thead><tr><th>Ref</th><th>Model</th><th>Fidelity</th><th>Source</th></tr></thead><tbody>{info.models.map((model, index) => <tr data-model-ref={model.ref} key={`${model.ref}-${index}`}><td className="mono lab-model-ref">{model.ref}</td><td className="lab-model-detail">{model.model}{model.private && <> <span className="badge" data-status="neutral" data-variant="tag" title="Private model; not run natively">Private</span></>}{model.verified === false && <> <span className="badge" data-status="warning" data-variant="tag">Unverified</span></>}{(model.mpn || model.footprint) && <div className="muted"><MetaRow items={[...(model.mpn ? [<span className="mono">{model.mpn}</span>] : []), ...(model.footprint ? [model.footprint] : [])]} /></div>}</td><td className="lab-model-fidelity">{model.fidelity === 'unsupported' ? <span className="badge" data-status="neutral">Not modeled</span> : fidelityLabels[model.fidelity] ?? model.fidelity}</td><td className="lab-model-detail">{model.source}</td></tr>)}</tbody></table></div></section>
    <section id="lab-backends"><h2 className="section-title">Backends</h2>{info.backends.map((backend, index) => <div className="record-row lab-backend" data-backend-name={backend.name} key={`${backend.name}-${index}`}><strong>{backend.name}</strong><span><span className="badge" data-status={backend.available ? 'pass' : 'neutral'}>{backend.available ? 'Available' : 'Missing'}</span></span><span className="muted">{backend.detail}{/qemu|renode/i.test(backend.name) && ' Local CLI only.'}{/picsimlab/i.test(backend.name) && ' Discovery only.'}</span></div>)}</section>
    </div>
  </details>
}

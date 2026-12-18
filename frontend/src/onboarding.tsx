import { BookOpen, ChevronRight, Compass } from 'lucide-react'
import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useApi } from './api'
import type { LocalHealth } from './api'
import { PageHeading, Section } from './ui'

const completionKey = 'tenderlens-tour-complete-v1'
const steps = [
  {title: 'Review priorities', description: 'Use the Dashboard to find deadlines, pending decisions and preparation tasks.', route: '/'},
  {title: 'Trace a finding to the PDF', description: 'Open Analyze Document and follow a citation to its source page.', route: '/analyze', sample: '/analyze/1'},
  {title: 'Inspect eligibility criteria', description: 'Check the required value, exact comparison and evidence before assessing a criterion.', route: '/eligibility'},
  {title: 'Compare company facts', description: 'Open Assessment to distinguish the company’s eligibility outcome from evidence gaps.', route: '/assessment'},
  {title: 'Prepare the submission', description: 'Review missing mandatory documents and open the Checklist to plan preparation.', route: '/document-readiness'},
  {title: 'Review amendment impact', description: 'Compare the registered and proposed values before making an explicit approval decision in your local workspace.', route: '/amendments'},
]

export function Onboarding({demo}: {demo: boolean}) {
  const location = useLocation()
  const navigate = useNavigate()
  const [completed, setCompleted] = useState(() => localStorage.getItem(completionKey) === 'true')
  const [index, setIndex] = useState<number | null>(null)

  function go(next: number) {
    setIndex(next)
    navigate(demo ? steps[next].sample ?? steps[next].route : steps[next].route)
  }

  function finish() {
    localStorage.setItem(completionKey, 'true')
    setCompleted(true)
    setIndex(null)
  }

  if (index !== null) {
    const step = steps[index]
    return <aside className="panel panel-body tour-step" aria-label="Product tour">
      <div className="stack" aria-live="polite">
        <small className="muted">Step {index + 1} of {steps.length}</small>
        <h2>{step.title}</h2><p>{step.description}</p>
      </div>
      <div className="actions tour-actions">
        <button className="button" onClick={finish}>Skip tour</button>
        <button className="button" disabled={index === 0} onClick={() => go(index - 1)}>Back</button>
        {index === steps.length - 1
          ? <button className="button primary" onClick={finish}>Finish</button>
          : <button className="button primary" onClick={() => go(index + 1)}>Next <ChevronRight size={15} /></button>}
      </div>
    </aside>
  }

  const help = location.pathname === '/help'
  if (!help && (completed || location.pathname !== '/')) return null
  return <section className="panel panel-body tour-welcome">
    <Compass size={22} aria-hidden />
    <div>
      <h2>{help ? 'Product tour' : 'Welcome to TenderLens'}</h2>
      <p className="muted">Follow a tender from source evidence to a bid decision in six steps.</p>
    </div>
    <div className="actions">
      {!help && <button className="button" onClick={finish}>Skip tour</button>}
      <button className="button primary" onClick={() => go(0)}>{help ? 'Restart tour' : 'Start tour'}</button>
    </div>
  </section>
}

export function HelpCenter() {
  const demo = useApi<LocalHealth>('/health').data?.demo
  return <div className="stack">
    <PageHeading title="Help Center" />
    <Section title="Fictional tender walkthrough">
      <div className="panel-body stack">
        <p><strong>Campus IT Support Services</strong> asks for at least ₹30 lakh in annual turnover and a copy of the bidder’s incorporation certificate.</p>
        <ol className="help-steps">
          <li>Inspect page 1 for the exact threshold and supporting document.</li>
          <li>Compare the threshold with dated company financials. Record the certificate separately as submission evidence.</li>
          <li>Review the corrigendum’s deadline extension against the registered deadline before approving a change.</li>
        </ol>
        {demo && <div className="actions">
          <Link className="button primary" to="/analyze/1"><BookOpen size={16} />Open sample tender</Link>
          <Link className="button" to="/amendments">Review sample corrigendum</Link>
        </div>}
      </div>
    </Section>
  </div>
}

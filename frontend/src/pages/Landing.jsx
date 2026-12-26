import { useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import {
  BookOpen,
  Menu,
  Play,
  Plus,
  FileChartColumn,
  ChartNoAxesCombined,
  ShieldCheck,
  ArrowRight,
  ArrowUp,
} from 'lucide-react'
import { Brand } from '../components/Shared'
import { GoogleMark } from '../components/GoogleMark'
import { Modal, Content, Trigger } from '../components/ui/dialog'
import { supabase } from '../lib/supabase'
const steps = [
  [
    'Choose an annual report',
    'Start with the complete annual report PDF for one supported company. Check the company name and financial year on the cover.',
  ],
  [
    'Read the statements',
    'FinInsight identifies the income statement, balance sheet and cash flow statement, then checks reporting periods, currency and units.',
  ],
  [
    'Trace the results',
    'Financial ratios and risk assessments include their source figures. If the evidence is incomplete, the result is marked unavailable or not assessed.',
  ],
]
const features = [
  [
    FileChartColumn,
    'Financial statements',
    'See revenue, profit and cash flow in context, with references to the original report pages.',
  ],
  [
    ChartNoAxesCombined,
    'Financial health',
    'Explore profitability, liquidity, leverage, cash flow and growth, including how each contributes to the score.',
  ],
  [
    ShieldCheck,
    'Risk assessments',
    'Review seven checks, from falling operating margins to debt stress, and see which checks need more evidence.',
  ],
]
const faq = [
  [
    'Which reports are supported?',
    'Use a full annual report PDF up to 25 MB from TCS, Infosys, Wipro, HCLTech or Tech Mahindra. Text-based PDFs work best.',
  ],
  [
    'Why might a score be unavailable?',
    'A score requires verified financial inputs. Missing or conflicting figures can prevent a score even when other results are available.',
  ],
  [
    'Does “not assessed” mean there is no risk?',
    'No. It means the available evidence is insufficient to evaluate that risk.',
  ],
  [
    'Who can access my reports?',
    'Reports are kept in private storage. Access through FinInsight requires a signed-in account that owns the report.',
  ],
]
const links = (
  <>
    <a href="#analysis">Analysis</a>
    <a href="#companies">Supported companies</a>
    <a href="#faq">FAQ</a>
  </>
)
export default function Landing({ session, expired }) {
  const { state } = useLocation()
  const navigate = useNavigate()
  const [login, show] = useState(Boolean(state?.from || expired))
  const [menu, open] = useState(false)
  const [step, setStep] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  async function google() {
    setBusy(true)
    setError(false)
    try {
      sessionStorage.setItem('returnTo', state?.from || '/dashboard')
      const { error } = await supabase.auth.signInWithOAuth({
        provider: 'google',
        options: { redirectTo: location.origin + '/auth/callback' },
      })
      if (error) throw error
    } catch {
      setError(true)
      setBusy(false)
    }
  }
  return (
    <div className="landing" id="top">
      <div className="wrap">
        <header>
          <Brand />
          <nav>{links}</nav>
          <Modal>
            <Trigger className="guide">
              <BookOpen size={18} strokeWidth={1.5} />
              Report guide
            </Trigger>
            <Content
              title="Annual report guide"
              description="Choose the right document for analysis."
            >
              <ol className="list-decimal pl-5 space-y-3">
                <li>
                  Use the full annual report from the company’s investor
                  relations page.
                </li>
                <li>
                  Check that the PDF includes all three financial statements and
                  notes, preferably with selectable text.
                </li>
                <li>
                  Use an unlocked PDF up to 25 MB. Match the financial year to
                  the year ending date.
                </li>
              </ol>
            </Content>
          </Modal>
          <Modal open={menu} onOpenChange={open}>
            <Trigger aria-label="Open navigation" className="mobile">
              <Menu />
            </Trigger>
            <Content
              title="FinInsight AI"
              description="Explore"
              className="drawer"
            >
              <nav onClick={() => open(false)}>{links}</nav>
            </Content>
          </Modal>
        </header>
        <main>
          <section className="hero">
            <div className="intro">
              <div className="eyebrow">Annual report analysis</div>
              <h1>
                Financial clarity,
                <br />
                <em>page by page.</em>
              </h1>
              <p>
                Understand a company’s financial health, spot risks and trace
                the numbers back to its annual report.
              </p>
              <div className="actions">
                <button
                  className="pill"
                  disabled={session === undefined}
                  onClick={() =>
                    session ? navigate('/dashboard') : show(true)
                  }
                >
                  {session ? 'Open dashboard' : 'Get Started'}
                  <ArrowRight size={18} />
                </button>
                <a href="#how">
                  <span>
                    <Play size={12} fill="currentColor" />
                  </span>
                  How it works
                </a>
              </div>
            </div>
            <div className="art">
              <img
                src="/report.webp"
                alt=""
                width="1448"
                height="1086"
                fetchPriority="high"
              />
            </div>
          </section>
          <section id="companies">
            <h2>Supported IT services companies</h2>
            <div className="wordmarks">
              <span aria-label="TCS">tcs</span>
              <span>Infosys</span>
              <span>wipro</span>
              <span>HCLTech</span>
              <span>
                Tech
                <br />
                Mahindra
              </span>
            </div>
          </section>
          <section className="blockRow" id="how">
            <div>
              <div className="eyebrow">How it works</div>
              <h2>
                From report <em>to insight.</em>
              </h2>
            </div>
            <div>
              {steps.map(([label, copy], index) => (
                <div className="step" key={label}>
                  <button
                    aria-expanded={step === index}
                    aria-controls={'step' + index}
                    onClick={() => setStep(index === step ? -1 : index)}
                  >
                    <span>0{index + 1}</span>
                    {label}
                    <Plus />
                  </button>
                  <p id={'step' + index} hidden={index !== step}>
                    {copy}
                  </p>
                </div>
              ))}
            </div>
          </section>
          <section id="analysis">
            <div className="eyebrow">Analysis</div>
            <h2>
              What the numbers <em>reveal.</em>
            </h2>
            <div className="features">
              {features.map(([Icon, label, copy]) => (
                <article key={label}>
                  <Icon size={32} strokeWidth={1.4} />
                  <h3>{label}</h3>
                  <p>{copy}</p>
                </article>
              ))}
            </div>
          </section>
          <section id="faq" className="blockRow">
            <h2>
              Common <em>questions.</em>
            </h2>
            <div>
              {faq.map(([label, copy]) => (
                <details key={label}>
                  <summary>
                    {label}
                    <Plus />
                  </summary>
                  <p>{copy}</p>
                </details>
              ))}
            </div>
          </section>
        </main>
        <footer>
          <Brand />
          <a href="#top">
            Back to top <ArrowUp size={16} />
          </a>
        </footer>
      </div>
      <Modal open={login && !session} onOpenChange={show}>
        <Content
          title="Sign in to FinInsight AI"
          description={
            expired
              ? 'Your session expired. Sign in again to continue.'
              : 'Use your Google account to access your workspace.'
          }
        >
          {!supabase ? (
            <p role="alert">Sign-in is unavailable right now.</p>
          ) : (
            <button className="google" disabled={busy} onClick={google}>
              <GoogleMark />
              {busy ? 'Opening Google…' : 'Continue with Google'}
            </button>
          )}
          {error && <p role="alert">Couldn’t open Google. Please try again.</p>}
        </Content>
      </Modal>
    </div>
  )
}

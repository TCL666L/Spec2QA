import { useEffect, useState } from 'react'
import { Play } from 'lucide-react'
import { formatTime, isTerminal, request, statusLabel } from './api'
import type { Task, TaskEvent } from './api'

type CaseStatus = 'passed' | 'failed' | 'error' | 'skipped' | 'observed'
type CasePlan = { id: string; steps: unknown[]; assertions: unknown[]; issues: string[]; observation_only?: boolean }
type Plan = { id: string; target: string; version: number; cases: CasePlan[]; origin: 'manual' | 'model' }
type PlanLink = { id: string; origin: Plan['origin']; created_at: string }
type RunLink = { id: string; plan_id: string; target: string; status: Task['status']; created_at: string; stats: Record<CaseStatus, number> }
type CollectionItem = { name: string; price: string }
type Check = { op: string; expected: string; actual: string; passed: boolean;
  collection?: { items: CollectionItem[] }; collection_actual?: { items: CollectionItem[]; notices: string[] } }
type Row = { id: string; title: string; status: CaseStatus; elapsed_ms: number; url: string; reason: string; observation?: string;
  checks: Check[]; screenshots: number[]; steps: { op: string; status: string; actual?: string }[] }
type Diagnostic = { id: string; case_ids: string[]; category: string; severity: string; reason: string; screenshot?: number;
  requirements: { id: string; quote: string; locator: string }[]; check: Check; steps: string[] }
type Run = { id: string; target: string; plan_id: string; task: Task; stats: Record<CaseStatus, number>;
  results: Row[]; diagnostics: Diagnostic[]; comparison?: { id: string; before: CaseStatus; after: CaseStatus }[] }

const labels: Record<CaseStatus, string> = { passed: '通过', failed: '断言失败', error: '执行错误', skipped: '阻塞或跳过', observed: '观察完成' }
const categories: Record<string, string> = { product: '软件缺陷', script: '脚本或定位问题', environment: '环境异常', unclear: '待人工判断' }

type Props = { taskId: string; version: number; confirmed: boolean; target: string; cases: { id: string; title: string }[] }

export function QAExecution({ taskId, version, confirmed, target, cases }: Props) {
  const [selected, setSelected] = useState(cases.slice(0, 16).map(item => item.id))
  const [links, setLinks] = useState<PlanLink[]>([])
  const [plan, setPlan] = useState<Plan>()
  const [history, setHistory] = useState<RunLink[]>([])
  const [run, setRun] = useState<Run>()
  const [runId, setRunId] = useState('')
  const [events, setEvents] = useState<TaskEvent[]>([])
  const [runTarget, setRunTarget] = useState(target)
  const [runSelection, setRunSelection] = useState<string[]>([])
  const [authorized, setAuthorized] = useState(false)
  const [reviewed, setReviewed] = useState(false)
  const [forms, setForms] = useState(false)
  const [previous, setPrevious] = useState('')
  const [script, setScript] = useState('')
  const [draft, setDraft] = useState<string>()
  const [busy, setBusy] = useState('')
  const [issue, setIssue] = useState('')

  function configure(data: Plan) {
    setPlan(data); setRunSelection(data.cases.map(item => item.id)); setScript(''); setDraft(undefined)
    setRunTarget(data.target); setReviewed(false); setAuthorized(false); setForms(false); setPrevious('')
  }

  function reload() {
    void request<PlanLink[]>(`/qa/${taskId}/execution-plans?version=${version}`).then(setLinks).catch(() => setIssue('执行计划暂不可用。'))
    void request<RunLink[]>(`/qa/${taskId}/runs`).then(setHistory).catch(() => setIssue('执行历史暂不可用。'))
  }

  useEffect(() => {
    reload()
    const previousRun = new URLSearchParams(location.hash.split('?')[1] || '').get('run')
    if (previousRun) setRunId(previousRun)
  }, [taskId, version])

  useEffect(() => {
    if (!runId) return
    let alive = true
    setEvents([])
    const refresh = () => request<Run>(`/qa-runs/${runId}`).then(row => { if (alive) setRun(row) })
      .catch(error => { if (alive) setIssue(error.message) })
    void refresh()
    const stream = new EventSource(`/api/tasks/${runId}/events`)
    stream.onmessage = ({ data }) => {
      if (!alive) return
      const event = JSON.parse(data) as TaskEvent
      setEvents(current => [...current, event])
      if (event.type === 'step' || event.type === 'file') void refresh()
      if (event.type === 'status' && isTerminal(event.data.status)) { stream.close(); void refresh(); reload() }
    }
    return () => { alive = false; stream.close() }
  }, [runId])

  async function generate(manual: boolean) {
    setBusy(manual ? '正在校验计划' : '正在生成计划'); setIssue('')
    try {
      const result = await request<Plan>(`/qa/${taskId}/execution-plans`, {
        method: 'POST', body: JSON.stringify({ version, case_ids: manual && plan ? plan.cases.map(item => item.id) : selected,
          ...(manual ? { draft: JSON.parse(draft || '{}') } : {}) }),
      })
      configure(result); reload()
    } catch (error) { setIssue((error as Error).message) } finally { setBusy('') }
  }

  async function execute() {
    if (!plan) return
    setBusy('正在启动'); setIssue('')
    try {
      const launched = await request<Run>('/qa-runs', { method: 'POST', body: JSON.stringify({
        plan_id: plan.id, case_ids: runSelection, target: runTarget, authorized, reviewed, allow_submit: forms, previous_run: previous || null,
      }) })
      setRun(launched); setRunId(launched.id); setReviewed(false); setAuthorized(false)
    } catch (error) { setIssue((error as Error).message) } finally { setBusy('') }
  }

  async function reopenPlan(id: string) {
    try { configure(await request<Plan>(`/qa-plans/${id}`)) } catch (error) { setIssue((error as Error).message) }
  }

  async function retry(failed: boolean) {
    if (!run) return
    try {
      const source = await request<Plan>(`/qa-plans/${run.plan_id}`)
      configure(source); setPrevious(run.id); setRunTarget(run.target)
      setRunSelection(run.results.filter(item => !failed || item.status === 'failed').map(item => item.id))
    } catch (error) { setIssue((error as Error).message) }
  }

  async function showScript() {
    if (!plan) return
    try {
      const response = await fetch(`/api/qa-plans/${plan.id}/script`)
      if (!response.ok) throw new Error('脚本暂不可用。')
      setScript(await response.text())
    } catch (error) { setIssue((error as Error).message) }
  }

  const shot = events.filter(event => event.type === 'screenshot').at(-1)?.data.step ?? run?.results.at(-1)?.screenshots.at(-1)
  const running = run && !isTerminal(run.task.status)

  return <section className="card qa-section">
    <div className="card-title"><span className="section-icon"><Play size={17} /></span><h2>Playwright 功能测试</h2></div>
    {confirmed ? <>
      <details><summary>选择要转换的设计用例（{selected.length}）</summary><div className="qa-scope">
        {cases.map(item => <label key={item.id}><input type="checkbox" checked={selected.includes(item.id)}
          disabled={selected.length === 16 && !selected.includes(item.id)}
          onChange={e => setSelected(current => e.target.checked ? [...current, item.id] : current.filter(id => id !== item.id))} />
          {item.id} · {item.title}</label>)}</div></details>
      <div className="artifact-list">
        <button className="button secondary" disabled={!!busy || !selected.length} onClick={() => void generate(false)}>生成执行计划</button>
        <button className="button secondary" disabled={!!busy} onClick={() => setDraft(JSON.stringify({ cases: [] }, null, 2))}>导入人工核对计划</button>
        {!!links.length && <label>查看保存的计划 <select aria-label="执行计划版本" value={plan?.id || ''} onChange={e => void reopenPlan(e.target.value)}>
          <option value="">选择计划</option>{links.map(item => <option key={item.id} value={item.id}>{item.origin === 'model' ? '模型生成' : '人工核对'} · {formatTime(item.created_at)}</option>)}
        </select></label>}
      </div>
    </> : <p className="empty-small">确认测试设计版本后，可以转换为执行计划。</p>}
    {draft !== undefined && <div className="qa-editor"><label>执行计划 JSON<textarea rows={12} spellCheck={false} value={draft} onChange={e => setDraft(e.target.value)} /></label>
      <button className="button secondary" disabled={!!busy} onClick={() => void generate(true)}>校验并保存计划</button></div>}
    {plan && <div className="qa-editor">
      <div className="artifact-list">
        <button className="button secondary" onClick={() => void showScript()}>查看 Pytest 脚本</button>
        <a className="button secondary" href={`/api/qa-plans/${plan.id}/script?download=true`} download>下载 Pytest 脚本</a>
        <button className="button secondary" onClick={() => setDraft(JSON.stringify({ cases: plan.cases.map(({id, steps, assertions}) => ({id, steps, assertions})) }, null, 2))}>编辑计划</button>
      </div>
      {script && <details open><summary>Python 脚本</summary><pre className="qa-script">{script}</pre></details>}
      {plan.cases.map(item => <details className="qa-case" key={item.id}><summary><strong>{item.id}</strong><small>{item.issues.length ? '待修订' : item.observation_only ? '仅观察，待执行确认' : '校验完成，待执行确认'}</small></summary>
        <pre className="qa-script">{JSON.stringify({ steps: item.steps, assertions: item.assertions }, null, 2)}</pre>
        {item.issues.map(problem => <p key={problem} className="error-text">{problem}</p>)}</details>)}
      <label>执行目标<input value={runTarget} type="url" onChange={e => { setRunTarget(e.target.value); setAuthorized(false) }} /></label>
      <div className="qa-scope">{plan.cases.map(item => <label key={item.id}><input type="checkbox" checked={runSelection.includes(item.id)}
        onChange={e => setRunSelection(current => e.target.checked ? [...current, item.id] : current.filter(id => id !== item.id))} />{item.id}</label>)}</div>
      {previous && <p className="muted">回归使用原计划及断言。</p>}
      <label><input type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} />我已核对测试数据和断言。</label>
      <label><input type="checkbox" checked={authorized} onChange={e => setAuthorized(e.target.checked)} />我已授权访问此测试环境。</label>
      <label><input type="checkbox" checked={forms} disabled={plan.cases.every(item => item.observation_only)}
        onChange={e => { setForms(e.target.checked); setAuthorized(false) }} />允许提交指定的测试表单。</label>
      <button className="button primary" disabled={!!busy || !!running || !reviewed || !authorized || !runSelection.length} onClick={() => void execute()}>执行选中用例</button>
    </div>}
    {busy && <p role="status">{busy}</p>}
    {issue && <p className="error-text" role="alert">{issue}</p>}
    {run && <div className="qa-section">
      <div className="card-heading"><h3>执行结果</h3><span className={`status pill ${run.task.status}`}>{statusLabel[run.task.status]}</span></div>
      <div className="qa-review">{Object.entries(run.stats).map(([status, count]) => <span key={status}>{labels[status as CaseStatus]} {count}</span>)}</div>
      <p className="muted">{run.target}</p>
      {run.task.error && <p className="error-text">{run.task.error}</p>}
      {shot && <img className="qa-run-shot" alt="功能测试浏览器截图" src={`/api/tasks/${run.id}/screenshots/${shot}`} />}
      <details open><summary>实际执行日志</summary><div className="log-view" role="log">
        {events.filter(e => e.type === 'browser' || e.type === 'agent').map((event, i) => <div className="log-line" key={i}>
          <time>{formatTime(event.created_at)}</time><span>{(event.type === 'browser'
            ? [event.data.case_id, event.data.op, event.data.actual, event.data.message, event.data.status]
            : [event.data.message, event.data.status]).filter(Boolean).join(' · ')}</span>
        </div>)}</div></details>
      {run.results.map(row => <details className="qa-case" key={row.id}><summary><strong>{row.id} · {row.title}</strong><small>{labels[row.status]} · {row.elapsed_ms} ms</small></summary>
        <p>{row.url} {row.reason}</p>
        {row.observation && <p>{row.observation}</p>}
        {row.checks.map((check, i) => <div key={i}>
          <p>{row.status === 'observed' ? '观察比对' : check.passed ? '通过' : '失败'} · {check.op} · 预期 {check.expected} · 实际 {check.actual}</p>
          {check.collection_actual && <details><summary>逐条目浏览器证据（{check.collection_actual.items.length}）</summary>
            {!!check.collection?.items.length && <p>预期条目 · {check.collection.items.map(item => [item.name, item.price].filter(Boolean).join(' · ')).join('；')}</p>}
            {check.collection_actual.items.map((item, index) => <p key={index}>{index + 1}. {item.name || '缺少名称'} · {item.price || '缺少有效价格'}</p>)}
            {check.collection_actual.notices.map((notice, index) => <p key={index}>实际提示 · {notice}</p>)}
          </details>}
        </div>)}
        {row.screenshots.map(index => <a key={index} href={`/api/tasks/${run.id}/screenshots/${index}`} target="_blank" rel="noreferrer">查看截图 {index} </a>)}
      </details>)}
      <h3>缺陷与诊断</h3>
      {!run.diagnostics.length && <p className="muted">暂无已记录的断言诊断。</p>}
      {run.diagnostics.map(item => <details className="qa-case" key={item.id}><summary><strong>{item.id} · {categories[item.category]}</strong><small>{item.severity} · {item.case_ids.join('、')}</small></summary>
        <p>{item.reason}</p><p>预期 {item.check.expected} · 实际 {item.check.actual}</p>
        {item.requirements.map(req => <blockquote key={req.id}>{req.quote}<small>{req.locator}</small></blockquote>)}
        <ol>{item.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
        {item.screenshot && <a href={`/api/tasks/${run.id}/screenshots/${item.screenshot}`} target="_blank" rel="noreferrer">查看失败截图</a>}
      </details>)}
      {!!run.comparison?.length && <div><h3>回归前后对比</h3>{run.comparison.map(item => <p key={item.id}>{item.id} · {labels[item.before]} → {labels[item.after]}</p>)}</div>}
      <div className="artifact-list">
        {run.task.files?.map(file => <a key={file.id} className="button secondary" href={`/api/tasks/${run.id}/files/${file.id}`} download={file.name}>{file.name}</a>)}
        <button className="button secondary" disabled={!!running || !run.stats.failed} onClick={() => void retry(true)}>回归失败用例</button>
        <button className="button secondary" disabled={!!running || !run.results.length} onClick={() => void retry(false)}>使用此历史计划</button>
      </div>
    </div>}
    {!!history.length && <details><summary>功能测试历史（{history.length}）</summary><div className="artifact-list">
      {history.map(item => <button key={item.id} className="button secondary" onClick={() => setRunId(item.id)}>{formatTime(item.created_at)} · {statusLabel[item.status]} · {item.target}</button>)}
    </div></details>}
  </section>
}

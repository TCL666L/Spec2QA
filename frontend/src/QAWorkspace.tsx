import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { ClipboardCheck, FileUp, FlaskConical, ListChecks, PanelTop, Play, ShieldCheck } from 'lucide-react'
import { formatTime, isTerminal, request, statusLabel } from './api'
import type { KnowledgeBase, KnowledgeDetails, KnowledgeDocument, Task, TaskEvent } from './api'
import { QAExecution } from './QAExecution'

type Scope = 'interface' | 'forms' | 'navigation'
type Approach = 'exploration' | 'requirements'
type Case = { id: string; requirement_ids: string[]; module: string; title: string; type: string; priority: string;
  preconditions: string; data: string; steps: { action: string; detail: string; element_id: string }[]; expected: string;
  assertions: { kind: string; detail: string; element_id: string }[]; automation_ready: boolean; questions: string[];
  expected_basis: 'requirement' | 'assumption'; boundary?: { requirement_id: string; value: number; expected_allowed: boolean } }
type Design = { plan: string; points: { title: string; requirement_ids: string[] }[]; cases: Case[] }
type Review = { verdict: 'acceptable' | 'revise' | 'human_review'; covered: number; requirement_count: number;
  findings: { code: string; detail: string; case_id: string }[]; semantic?: { reason: string } }
interface QADetail {
  request: { target: string; approach: Approach }
  evidence?: { requirements: { id: string; title: string; rule: string; source_id: string; quote: string }[];
    ambiguities: string[]; sources: { id: string; name: string; locator: string; content: string }[];
    observation: { title: string; excerpt: string; url: string; status: number; error?: string;
      screenshot_step?: number; elements: { id: string; role: string; label: string; locator: string }[] } }
  version?: number
  versions: { version: number; origin: string; confirmed_at?: string }[]
  revision?: { design: Design; review: Review }
  files: { id: string; name: string; size: number }[]
}

const scopeLabels: Record<Scope, string> = { interface: '页面与提示', forms: '表单与业务规则', navigation: '导航与可见流程' }
const kindLabels: Record<string, string> = { normal: '正常流程', negative: '异常输入', equivalence: '等价类', boundary: '边界值', required: '必填项', rule: '业务规则', combination: '组合场景' }
const verdictLabels: Record<Review['verdict'], string> = { acceptable: '评审通过', revise: '需要修订', human_review: '待人工评审' }

export function QAWorkspace({ taskId, onTask }: { taskId: string; onTask: (id: string) => void }) {
  const [target, setTarget] = useState('')
  const [prompt, setPrompt] = useState('')
  const [approach, setApproach] = useState<Approach>('requirements')
  const [scope, setScope] = useState<Scope[]>(['interface', 'forms'])
  const [authorized, setAuthorized] = useState(false)
  const [dynamic, setDynamic] = useState(true)
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [baseId, setBaseId] = useState('')
  const [upload, setUpload] = useState<KnowledgeDocument>()
  const [task, setTask] = useState<Task>()
  const [detail, setDetail] = useState<QADetail>()
  const [events, setEvents] = useState<TaskEvent[]>([])
  const [editor, setEditor] = useState('')
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState('')
  const [issue, setIssue] = useState('')

  useEffect(() => { request<KnowledgeBase[]>('/knowledge-bases').then(setBases).catch(() => setIssue('知识库列表暂不可用。')) }, [])
  useEffect(() => {
    if (!upload || upload.status !== 'processing') return
    const timer = window.setInterval(() => {
      request<KnowledgeDetails>(`/knowledge-bases/${upload.knowledge_base_id}`).then(data => {
        const current = data.documents.find(item => item.id === upload.id)
        if (current && current.status !== 'processing') setUpload(current)
      }).catch(() => setIssue('暂时无法读取需求文档的索引状态。'))
    }, 950)
    return () => window.clearInterval(timer)
  }, [upload])

  useEffect(() => {
    setTask(undefined); setDetail(undefined); setEvents([]); setEditing(false)
    if (!taskId) return
    let active = true
    const fromHistory = new URLSearchParams(location.hash.split('?')[1] || '').get('version')
    const read = () => Promise.all([request<Task>(`/tasks/${taskId}`), request<QADetail>(`/qa/${taskId}${fromHistory ? '?version=' + encodeURIComponent(fromHistory) : ''}`)])
      .then(([row, results]) => { if (active) { setTask(row); setDetail(results) } })
      .catch((error: Error) => { if (active) setIssue(error.message) })
    void read()
    const stream = new EventSource(`/api/tasks/${taskId}/events`)
    stream.onmessage = ({ data }) => {
      const event = JSON.parse(data) as TaskEvent
      if (!active) return
      setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event])
      if (event.type === 'status') {
        setTask(current => current ? { ...current, ...event.data } : current)
        if (isTerminal(event.data.status)) { stream.close(); void read() }
      }
    }
    return () => { active = false; stream.close() }
  }, [taskId])

  async function uploadFile(file: File) {
    setBusy('正在提交文档'); setIssue(''); setUpload(undefined)
    try {
      const uploaded = await request<KnowledgeDocument>(`/qa/uploads?filename=${encodeURIComponent(file.name)}`, {
        method: 'POST', body: file, headers: { 'Content-Type': 'application/octet-stream' },
      })
      setUpload(uploaded); setBaseId('')
      setBases(await request<KnowledgeBase[]>('/knowledge-bases'))
    } catch (error) { setIssue((error as Error).message) } finally { setBusy('') }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy || !authorized || upload && approach === 'requirements' && upload.status !== 'ready') return
    setBusy('正在创建任务'); setIssue('')
    try {
      const source = approach === 'requirements'
        ? { knowledge_base_id: upload?.knowledge_base_id || baseId || null, document_id: upload?.id ?? null } : {}
      const row = await request<Task>('/qa', { method: 'POST', body: JSON.stringify({ target, prompt, approach, scope, authorized, dynamic, ...source }) })
      onTask(row.id)
    } catch (error) { setIssue((error as Error).message) } finally { setBusy('') }
  }

  async function change(action: 'edit' | 'regenerate' | 'confirm') {
    if (!detail?.version || busy) return
    setBusy(action === 'confirm' ? '正在确认版本' : '正在重新评审'); setIssue('')
    try {
      const extra = action === 'edit' ? { design: JSON.parse(editor) } : {}
      const updated = await request<QADetail>(`/qa/${taskId}/${action}`, {
        method: 'POST', body: JSON.stringify({ version: detail.version, ...extra }),
      })
      setDetail(updated); setEditing(false)
    } catch (error) { setIssue((error as Error).message) } finally { setBusy('') }
  }

  async function version(number: string) {
    try { setDetail(await request<QADetail>(`/qa/${taskId}?version=${number}`)); setEditing(false) }
    catch (error) { setIssue((error as Error).message) }
  }

  const running = task && !isTerminal(task.status)
  const observation = detail?.evidence?.observation
  const latestShot = observation?.screenshot_step ?? events.filter(event => event.type === 'screenshot').at(-1)?.data.step
  const revision = detail?.revision
  const selectedVersion = detail?.versions.find(item => item.version === detail.version)
  const latest = selectedVersion?.version === detail?.versions[0]?.version
  const messages = events.filter(item => item.type === 'agent' || item.type === 'tool' || item.type === 'browser')

  return <div className="content qa-page">
    <section className="intro"><span className="intro-icon"><FlaskConical size={23} /></span>
      <div><h1>AI 自动化测试</h1><p>分析软件需求，观察授权页面，设计和评审功能测试用例。</p></div></section>
    <div className="qa-layout">
      <form className="card qa-form" onSubmit={submit}>
        <div className="card-title"><span className="section-icon"><ListChecks size={17} /></span><h2>测试设计任务</h2></div>
        <div className="mode-tabs" aria-label="测试模式">
          <button type="button" aria-pressed={approach === 'requirements'} onClick={() => setApproach('requirements')}>需求驱动</button>
          <button type="button" aria-pressed={approach === 'exploration'} onClick={() => setApproach('exploration')}>探索式测试</button>
        </div>
        <label>被测网址<input required type="url" value={target} onChange={e => setTarget(e.target.value)} placeholder="http://127.0.0.1:8765/login" /></label>
        <label>测试要求<textarea required minLength={4} maxLength={4000} value={prompt} onChange={e => setPrompt(e.target.value)} placeholder="说明希望覆盖的功能、规则和边界值。" /></label>
        {approach === 'requirements' && <div className="qa-source"><label>需求知识库<select value={baseId} onChange={e => { setBaseId(e.target.value); setUpload(undefined) }}>
          <option value="">使用文字需求或上传文件</option>{bases.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
          <label className="qa-upload"><FileUp size={16} /> 上传需求文件 <input aria-label="上传需求文件" type="file" accept=".pdf,.docx,.txt,.md"
            onChange={e => { const file = e.target.files?.[0]; if (file) void uploadFile(file) }} /></label>
          {upload && <p className="muted">{upload.filename} · {upload.status === 'ready' ? '索引完成' : upload.status === 'failed' ? upload.error || '索引失败' : '索引处理中'}</p>}</div>}
        <fieldset><legend>测试范围</legend><div className="qa-scope">{Object.entries(scopeLabels).map(([key, label]) => <label key={key}>
          <input type="checkbox" checked={scope.includes(key as Scope)} onChange={e => setScope(current => e.target.checked ? [...current, key as Scope] : current.filter(item => item !== key))} />{label}</label>)}</div></fieldset>
        <label className="qa-authorization"><input type="checkbox" checked={authorized} onChange={e => setAuthorized(e.target.checked)} />我已授权系统只读访问指定页面。</label>
        <label className="qa-authorization"><input type="checkbox" checked={dynamic} onChange={e => setDynamic(e.target.checked)} />观察 JavaScript 渲染页面</label>
        <p className="muted qa-guard"><ShieldCheck size={15} /> 设计期间只读观察。功能测试须确认计划和操作权限。</p>
        <button className="button primary" disabled={!!busy || !!running || !scope.length || !authorized || approach === 'requirements' && !!upload && upload.status !== 'ready'}>
          <Play size={15} />{busy || '生成测试设计'}</button>
        {issue && <p role="alert" className="error-text">{issue}</p>}
      </form>
      <section className="card qa-evidence"><div className="card-heading"><div className="card-title"><span className="section-icon"><PanelTop size={17} /></span><h2>网页证据</h2></div>
        {task && <span className={`status pill ${task.status}`}><i />{statusLabel[task.status]}</span>}</div>
        {latestShot ? <a href={`/api/tasks/${taskId}/screenshots/${latestShot}`} target="_blank" rel="noreferrer"><img alt="探索页面截图" src={`/api/tasks/${taskId}/screenshots/${latestShot}`} /></a>
          : <div className="preview-empty"><PanelTop size={22} /><p>等待浏览器观察证据</p></div>}
        {observation?.title && <p><strong>{observation.title}</strong> · HTTP {observation.status}</p>}
        {(task?.error || observation?.error) && <p className="error-text">{task?.error || observation?.error}</p>}
        {observation?.elements.length ? <details><summary>实际可见元素（{observation.elements.length}）</summary><ul className="smart-plan">
          {observation.elements.map(item => <li key={item.id}>{item.id} · {item.label || item.role} {item.locator && <code>{item.locator}</code>}</li>)}</ul></details> : null}
        <h3>实时执行日志</h3>
        <div className="log-view" role="log" aria-label="测试设计日志">{messages.length ? messages.map(item => <div className="log-line" key={item.id}>
          <time>{formatTime(item.created_at)}</time><span>{item.data.message}</span></div>) : <p className="empty-small">暂无任务进度。</p>}</div>
      </section>
    </div>

    {detail?.evidence && <section className="card qa-section"><div className="card-title"><h2>需求分析</h2></div>
      {detail.evidence.requirements.length ? detail.evidence.requirements.map(item => {
        const source = detail.evidence?.sources.find(entry => entry.id === item.source_id)
        return <article className="qa-requirement" key={item.id}><h3>{item.id} · {item.title}</h3><p>{item.rule}</p>
          <blockquote>{item.quote}<small>{source?.name} · {source?.locator}</small></blockquote></article>
      }) : <p className="empty-small">没有已核实的需求依据，探索用例的预期需确认。</p>}
      {detail.evidence.ambiguities.length > 0 && <ul className="smart-plan">{detail.evidence.ambiguities.map((item, i) => <li key={i}>{item}</li>)}</ul>}
    </section>}

    {revision && <section className="card qa-section"><div className="card-heading"><div className="card-title"><span className="section-icon"><ClipboardCheck size={17} /></span><h2>测试成果与评审</h2></div>
      <label className="qa-version">版本 <select aria-label="用例版本" value={detail.version} onChange={e => void version(e.target.value)}>
        {detail.versions.map(item => <option value={item.version} key={item.version}>v{item.version} · {item.origin}{item.confirmed_at ? ' · 已确认' : ''}</option>)}
      </select></label></div>
      <div className="qa-review"><strong>{verdictLabels[revision.review.verdict]}</strong><span>{revision.review.requirement_count ? `需求关联覆盖 ${revision.review.covered}/${revision.review.requirement_count}` : '需求关联覆盖不适用'}</span>
        <span>{revision.design.cases.length} 条用例</span>{selectedVersion?.confirmed_at && <span>已人工确认</span>}</div>
      <p>{revision.review.semantic?.reason ? `模型评审意见 · ${revision.review.semantic.reason}` : '语义评审结果不可用，请人工核对。'}</p>
      {!!revision.review.findings.length && <ul className="smart-plan" aria-label="评审问题">{revision.review.findings.map((item, i) => <li key={i}>{item.case_id && `${item.case_id} · `}{item.code === 'unconfirmed' && '待人工确认 · '}{item.detail}</li>)}</ul>}
      <details className="qa-plan"><summary>测试方案与测试点</summary><p>{revision.design.plan}</p><ul className="smart-plan">{revision.design.points.map((item, i) => <li key={i}>{item.title} {item.requirement_ids.join('、')}</li>)}</ul></details>
      <div className="artifact-list">{detail.files.map(file => <a className="button secondary" key={file.id} href={`/api/tasks/${taskId}/files/${file.id}`} download={file.name}>{file.name}</a>)}</div>
      <div className="artifact-list">
        <button className="button secondary" disabled={!latest || !!busy} onClick={() => { setEditing(!editing); setEditor(JSON.stringify(revision.design, null, 2)) }}>批量编辑用例</button>
        <button className="button secondary" disabled={!latest || !!busy} onClick={() => void change('regenerate')}>重新生成</button>
        <button className="button primary" disabled={!latest || !!busy || !!selectedVersion?.confirmed_at} onClick={() => void change('confirm')}>确认当前版本</button>
      </div>
      {editing && <div className="qa-editor"><label>用例 JSON<textarea rows={16} spellCheck={false} value={editor} onChange={e => setEditor(e.target.value)} /></label>
        <button className="button primary" disabled={!!busy} onClick={() => void change('edit')}>保存并评审</button></div>}
      <div className="qa-cases">{revision.design.cases.map((item, index) => <details className="qa-case" key={`${item.id}-${index}`}><summary>
        <strong>{item.id} · {item.title}</strong><small>{kindLabels[item.type]} · {item.priority} · {item.expected_basis === 'assumption' ? '预期待确认' : '有需求依据'}</small></summary>
        <p>{item.module} · {item.requirement_ids.join('、') || '待关联需求'} · {item.automation_ready ? '具备后续自动化条件' : '自动化条件待补充'}</p>
        <p><strong>前置条件</strong> {item.preconditions} <strong>数据</strong> {item.data}</p>
        <ol className="smart-plan">{item.steps.map((step, i) => <li key={i}>{step.detail} {step.element_id}</li>)}</ol>
        <p><strong>预期</strong> {item.expected}</p>
        {item.requirement_ids.map(key => { const req = detail.evidence?.requirements.find(record => record.id === key); return req && <blockquote key={key}>{req.quote}</blockquote> })}
        <ul className="smart-plan">{item.assertions.map((assertion, i) => <li key={i}>建议断言 · {assertion.detail}</li>)}</ul>
        {item.questions.map((question, i) => <p className="muted" key={i}>待确认 · {question}</p>)}
      </details>)}</div>
    </section>}
    {revision && detail?.version && <QAExecution key={`${taskId}-${detail.version}`} taskId={taskId}
      version={detail.version} confirmed={Boolean(selectedVersion?.confirmed_at)}
      cases={revision.design.cases} target={detail.request.target} />}
  </div>
}

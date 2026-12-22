import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  Activity, ArrowRight, ArrowUpRight, BookOpenText, Cable, Check, ChevronRight, Clock3,
  ClipboardCheck, FlaskConical, Globe2, History, ImageIcon, Layers3, LayoutGrid, ListTree, LoaderCircle,
  MessageSquare, PanelTop, Play, Rows3, Send, Sparkles, Terminal, Unplug, Workflow, X,
} from 'lucide-react'
import {
  channelLabel, deliveryLabel, formatTime, isTerminal, modeLabel, request, statusLabel,
} from './api'
import type { Mode, Models, Task, TaskEvent } from './api'
import type { KnowledgeBase, KnowledgeDetails, KnowledgeDocument } from './api'
import { AgentStages, SmartDetails } from './SmartDetails'
import { KnowledgePage } from './KnowledgePage'
import { EvaluationPage } from './EvaluationPage'
import { IntegrationsPage } from './IntegrationsPage'
import { QAWorkspace } from './QAWorkspace'

const pages = [
  { id: 'qa', label: 'AI 自动化测试', icon: ClipboardCheck },
  { id: 'workbench', label: '智能任务', icon: LayoutGrid },
  { id: 'knowledge', label: '知识库', icon: BookOpenText },
  { id: 'history', label: '任务历史', icon: History },
  { id: 'evaluation', label: '质量评测', icon: FlaskConical },
  { id: 'integrations', label: '平台接入', icon: Cable },
] as const

const stages = [
  { id: 'plan', label: '任务规划' },
  { id: 'route', label: '类型判断' },
  { id: 'execute', label: '任务执行' },
  { id: 'summarize', label: '结果汇总' },
]

const sample = '打开 https://example.com/，提取网页标题和主要内容。'
const smartSample = '帮我调研5个主流开源智能体框架，对比项目名称、GitHub Star 数、开源许可证、核心功能和适用场景，生成一份中文 Word 调研报告和 Excel 对比表。'
const pageSize = 25
type Page = typeof pages[number]['id']

function initialPage(): Page {
  return pages.find(page => `#${page.id}` === location.hash.split('?')[0])?.id ?? 'qa'
}

function qaTaskFromHash() { return new URLSearchParams(location.hash.split('?')[1] || '').get('task') || '' }

function TaskRows({ tasks, onSelect, full = false }: {
  tasks: Task[]; onSelect: (task: Task) => void; full?: boolean
}) {
  if (!tasks.length) {
    return <div className="empty-small"><Clock3 size={17} /> 暂无任务记录</div>
  }
  return <div className="task-rows">
    {tasks.map(task => {
      const Icon = task.mode === 'qa' ? ClipboardCheck : task.mode === 'smart' ? Sparkles : task.mode === 'browser' ? Globe2 : MessageSquare
      return <button className="task-row" key={task.id} onClick={() => onSelect(task)}>
        <span className="task-icon"><Icon size={17} /></span>
        <span className="task-row-text">
          <strong>{task.prompt}</strong>
          <small>{channelLabel[task.channel]} · {modeLabel[task.mode]} · {full ? new Date(task.created_at).toLocaleString('zh-CN') : formatTime(task.created_at)}</small>
        </span>
        <span className={`status pill ${task.status}`}><i />{statusLabel[task.status]}</span>
        <ChevronRight size={15} className="muted shrink-0" />
      </button>
    })}
  </div>
}

export function App() {
  const [page, setPage] = useState<Page>(initialPage)
  const [qaTaskId, setQATaskId] = useState(qaTaskFromHash)
  const [mode, setMode] = useState<Mode>('chat')
  const [prompt, setPrompt] = useState('')
  const [models, setModels] = useState<Models>()
  const [healthy, setHealthy] = useState<boolean>()
  const [modelChecks, setModelChecks] = useState<Partial<Record<Mode, { ok: boolean; message: string }>>>({})
  const [testing, setTesting] = useState<Mode>()
  const [tasks, setTasks] = useState<Task[]>([])
  const [historyError, setHistoryError] = useState('')
  const [hasMore, setHasMore] = useState(false)
  const [task, setTask] = useState<Task>()
  const [events, setEvents] = useState<TaskEvent[]>([])
  const [shot, setShot] = useState<number>()
  const [streamError, setStreamError] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [bases, setBases] = useState<KnowledgeBase[]>([])
  const [baseId, setBaseId] = useState('')
  const [documentId, setDocumentId] = useState('')
  const [scopeDocuments, setScopeDocuments] = useState<KnowledgeDocument[]>([])
  const textarea = useRef<HTMLTextAreaElement>(null)
  const log = useRef<HTMLDivElement>(null)

  function navigate(next: Page) {
    setPage(next)
    location.hash = next
  }

  function openQATask(id: string) {
    setQATaskId(id)
    setPage('qa')
    location.hash = `qa?task=${encodeURIComponent(id)}`
  }

  const refreshHistory = useCallback(async () => {
    try {
      const list = await request<Task[]>(`/tasks?limit=${pageSize}`)
      setTasks(list)
      setHasMore(list.length === pageSize)
      setHistoryError('')
    } catch {
      setHistoryError('任务历史暂不可用。')
    }
  }, [])

  const refreshBases = useCallback(async () => {
    try {
      setBases(await request<KnowledgeBase[]>('/knowledge-bases'))
    } catch {
      setBases([])
    }
  }, [])

  useEffect(() => {
    if (page === 'knowledge' || (page === 'workbench' && mode === 'smart')) void refreshBases()
  }, [page, mode, refreshBases])

  useEffect(() => {
    setScopeDocuments([])
    if (!baseId || mode !== 'smart' || page !== 'workbench') return
    let ignore = false
    request<KnowledgeDetails>('/knowledge-bases/' + baseId).then(value => {
      if (!ignore) setScopeDocuments(value.documents.filter(doc => doc.status === 'ready'))
    }).catch(() => { if (!ignore) setScopeDocuments([]) })
    return () => { ignore = true }
  }, [baseId, mode, page])

  useEffect(() => {
    const syncPage = () => { setPage(initialPage()); setQATaskId(qaTaskFromHash()) }
    window.addEventListener('hashchange', syncPage)
    async function getHealth() {
      try {
        await request('/health')
        setHealthy(true)
        setModels(await request<Models>('/models'))
      } catch {
        setHealthy(false)
      }
    }
    void getHealth()
    void refreshHistory()
    const timer = window.setInterval(getHealth, 15000)
    return () => {
      window.removeEventListener('hashchange', syncPage)
      window.clearInterval(timer)
    }
  }, [refreshHistory])

  const taskId = task?.id
  const taskChannel = task?.channel
  useEffect(() => {
    if (!taskId) return
    const source = new EventSource(`/api/tasks/${taskId}/events`)
    let terminal = false
    let deliveryDone = taskChannel === 'web'
    source.onopen = () => setStreamError(false)
    source.onerror = () => setStreamError(true)
    source.onmessage = ({ data }) => {
      const event: TaskEvent = JSON.parse(data)
      setEvents(current => current.some(entry => entry.id === event.id) ? current : [...current, event])
      if (event.type === 'status') {
        setTask(current => current?.id === taskId ? { ...current, ...event.data } : current)
        if (isTerminal(event.data.status)) {
          terminal = true
          if (deliveryDone) source.close()
          void refreshHistory()
        }
      }
      if (event.type === 'platform') {
        deliveryDone = event.data.state !== 'pending'
        setTask(current => current?.id === taskId ? { ...current, platform_delivery: {
          state: event.data.state, error: deliveryDone && event.data.state !== 'sent' ? event.data.message : null,
        } } : current)
        if (deliveryDone && terminal) source.close()
      }
    }
    return () => source.close()
  }, [taskId, taskChannel, refreshHistory])

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [events])

  function select(selected: Task) {
    if (selected.mode === 'feishu_group') { location.hash = `integrations?groupTask=${selected.id}`; return }
    if (selected.mode === 'qa') { openQATask(selected.id); return }
    if (selected.mode === 'qa_run') {
      void request<{ task_id: string; version: number }>(`/qa-runs/${selected.id}`).then(run => {
        setPage('qa')
        setQATaskId(run.task_id)
        location.hash = `qa?task=${encodeURIComponent(run.task_id)}&run=${encodeURIComponent(selected.id)}&version=${run.version}`
      }).catch(() => setHistoryError('无法打开功能测试记录。'))
      return
    }
    setMode(selected.mode)
    navigate('workbench')
    if (selected.id === taskId) return
    setEvents([])
    setShot(undefined)
    setStreamError(false)
    setTask(selected)
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!prompt.trim() || submitting) return
    setSubmitting(true)
    setSubmitError('')
    try {
      const scope = mode === 'smart' && baseId ? { knowledge_base_id: baseId, document_id: documentId || null } : {}
      const created = await request<Task>('/tasks', { method: 'POST', body: JSON.stringify({ mode, prompt, ...scope }) })
      select(created)
      setPrompt('')
      void refreshHistory()
    } catch (error) {
      setSubmitError((error as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  async function testModel() {
    const currentMode = mode
    setTesting(currentMode)
    try {
      await request(`/models/test?mode=${currentMode}`, { method: 'POST' })
      setModelChecks(current => ({ ...current, [currentMode]: { ok: true, message: '模型连接测试通过' } }))
    } catch (error) {
      setModelChecks(current => ({ ...current, [currentMode]: { ok: false, message: (error as Error).message } }))
    } finally {
      setTesting(undefined)
    }
  }

  async function moreHistory() {
    try {
      const more = await request<Task[]>(`/tasks?limit=${pageSize}&offset=${tasks.length}`)
      setTasks(current => [...current, ...more.filter(entry => !current.some(task => task.id === entry.id))])
      setHasMore(more.length === pageSize)
      setHistoryError('')
    } catch {
      setHistoryError('无法加载更多任务。')
    }
  }

  const currentPage = pages.find(item => item.id === page)!
  const phase = events.filter(event => event.type === 'step')
  const latestStage = phase.at(-1)?.data.stage
  const logs = events.filter(event => event.type === 'step' || event.type === 'browser' || event.type === 'agent' || event.type === 'tool' || event.type === 'platform')
  const shots = events.filter(event => event.type === 'screenshot')
  const screenshotStep = shot ?? shots.at(-1)?.data.step
  const output = task?.result || events.map(event => event.type === 'token' ? event.data.text : '').join('')
  const active = task?.status === 'running' || task?.status === 'queued'
  const model = models?.[mode]
  const check = modelChecks[mode]

  return <div className="app-shell">
    <aside className="sidebar">
      <button className="wordmark" onClick={() => navigate('qa')} aria-label="Spec2QA 首页">
        <span className="brand-icon"><Workflow size={23} strokeWidth={2.5} /></span>
        <span><strong>Spec2QA</strong><small>AI 测试与质量评测平台</small></span>
      </button>
      <nav aria-label="主导航">
        {pages.map(item => <button key={item.id} onClick={() => navigate(item.id)}
          className={`nav-item ${page === item.id ? 'selected' : ''}`} aria-current={page === item.id ? 'page' : undefined}>
          <item.icon size={18} strokeWidth={1.8} /> <span>{item.label}</span>
          {page === item.id && <ChevronRight className="nav-marker" size={15} />}
        </button>)}
      </nav>
      <div className="sidebar-footer">
        <span className="footer-icon"><Activity size={16} /></span>
        <span><strong>{healthy === undefined ? '检查服务' : healthy ? '本地服务在线' : '本地服务离线'}</strong><small>Spec2QA V2.6.1</small></span>
        <i className={healthy ? 'online-dot' : 'offline-dot'} />
      </div>
    </aside>

    <main className="main-view">
      <header className="topbar">
        <span className="breadcrumb"><Layers3 size={16} /> 工作空间 <ChevronRight size={13} /> <strong>{currentPage.label}</strong></span>
        {page === 'workbench' && <button className="button secondary test-button" onClick={testModel} disabled={testing !== undefined}>
          {testing !== undefined ? <LoaderCircle size={15} className="spin" /> : <Unplug size={15} />} 测试模型连接
        </button>}
      </header>

      {page === 'qa' ? <QAWorkspace taskId={qaTaskId} onTask={openQATask} /> : page === 'workbench' ? <div className="content">
        <section className="intro">
          <div className="intro-icon"><Sparkles size={21} strokeWidth={1.7} /></div>
          <div><h1>任务工作台</h1><p>通过 Spec2QA 运行对话、网页任务和智能办公流程。</p></div>
        </section>

        <div className="work-grid">
          <div className="column">
            <section className="card compose-card">
              <div className="card-title"><span className="section-icon"><Play size={17} /></span><h2>新建任务</h2></div>
              <form onSubmit={submit}>
                <div className="mode-tabs" aria-label="任务模式">
                  <button type="button" aria-pressed={mode === 'chat'} onClick={() => setMode('chat')}><MessageSquare size={16} /> 普通对话</button>
                  <button type="button" aria-pressed={mode === 'browser'} onClick={() => setMode('browser')}><Globe2 size={16} /> 浏览器任务</button>
                  <button type="button" aria-pressed={mode === 'smart'} onClick={() => setMode('smart')}><Sparkles size={16} /> 智能任务</button>
                </div>
                {mode === 'smart' && <div className="kb-scope">
                  <label>知识库<select aria-label="知识库" value={baseId} onChange={event => { setBaseId(event.target.value); setDocumentId('') }}>
                    <option value="">不使用知识库</option>
                    {bases.map(base => <option key={base.id} value={base.id}>{base.name}</option>)}
                  </select></label>
                  {baseId && <label>文档范围<select aria-label="文档范围" value={documentId} onChange={event => setDocumentId(event.target.value)}>
                    <option value="">整个知识库</option>
                    {scopeDocuments.map(document => <option key={document.id} value={document.id}>{document.filename}</option>)}
                  </select></label>}
                </div>}
                <textarea ref={textarea} aria-label="任务描述" value={prompt} onChange={event => setPrompt(event.target.value)}
                  maxLength={4000} placeholder={mode === 'smart' ? '描述调研或办公任务，指定需要的交付文件…' : mode === 'chat' ? '例如：帮我列一个产品调研提纲…' : '例如：打开公开网页并提取标题和主要内容…'}
                  onKeyDown={event => { if (event.ctrlKey && event.key === 'Enter') event.currentTarget.form?.requestSubmit() }} />
                <div className="compose-actions">
                  <button type="button" className="example-button" onClick={() => { setMode(mode === 'smart' ? 'smart' : 'browser'); setPrompt(mode === 'smart' ? smartSample : sample); textarea.current?.focus() }}>
                    <Sparkles size={14} /> {mode === 'smart' ? '框架调研示例' : '网页提取示例'}
                  </button>
                  <button className="button primary" disabled={!prompt.trim() || submitting} type="submit">
                    {submitting ? <LoaderCircle size={15} className="spin" /> : <Send size={15} />} 执行任务
                  </button>
                </div>
                {submitError && <p className="error-text" role="alert">{submitError}</p>}
              </form>
            </section>

            <section className="card execution-card">
              <div className="card-heading"><div className="card-title"><span className="section-icon"><ListTree size={18} /></span><h2>执行过程</h2></div>
                <span className={`status pill ${task?.status ?? 'idle'}`}><i />{task ? statusLabel[task.status] : '等待任务'}</span>
              </div>
              {task && <p className="current-task" title={task.prompt}>{task.prompt}</p>}
              {task?.mode === 'smart' ? <AgentStages task={task} events={events} /> : <ol className="stage-list">
                {stages.map((stage, index) => {
                  const reached = phase.some(event => event.data.stage === stage.id)
                  const running = active && latestStage === stage.id
                  const failed = task?.status === 'failed' && latestStage === stage.id
                  const stageClass = failed ? 'stage-failed' : running ? 'stage-current' : reached ? 'stage-done' : ''
                  return <li key={stage.id} className={stageClass} aria-label={failed ? `${stage.label}失败` : undefined}>
                    <span>{failed ? <X size={13} /> : running ? <LoaderCircle size={13} className="spin" /> : reached ? <Check size={13} /> : index + 1}</span>
                    {stage.label}
                  </li>
                })}
              </ol>}
              <div className="log-view" ref={log} role="log" aria-label="实时日志" tabIndex={0}>
                {logs.length ? logs.map(event => <div key={event.id} className="log-line">
                  <time>{formatTime(event.created_at)}</time><span>{event.data.message}</span>
                </div>) : <div className="log-empty"><Terminal size={16} /> 任务启动后将在这里显示实时日志</div>}
              </div>
              {streamError && <p className="error-text">日志连接中断，正在重连。</p>}
            </section>

            <section className="card result-card" aria-live="polite">
              <div className="card-heading"><div className="card-title"><span className="section-icon"><Rows3 size={17} /></span><h2>执行结果</h2></div>
                {task && <span className={`status pill ${task.status}`}><i />执行 {statusLabel[task.status]}</span>}
              </div>
              {task?.error && <p role="alert" className="error-text">{task.error}</p>}
              {task?.platform_delivery && <p className={task.platform_delivery.error ? 'error-text' : 'muted'}>
                {channelLabel[task.channel]} · {deliveryLabel[task.platform_delivery.state]}
                {task.platform_delivery.error && ` · ${task.platform_delivery.error}`}</p>}
              {output && <div className="result-text">{output}</div>}
              {!output && !task?.error && <p className="empty-small">{active ? '正在等待执行结果…' : '任务完成后将在这里显示结果。'}</p>}
              {task?.mode === 'browser' && (events.filter(event => event.type === 'sources').at(-1)?.data.sources ?? task.sources ?? []).map(item =>
                <details className="kb-fragment eval-note" key={item.id}><summary>网页证据 · {item.title}</summary><p>{item.summary}</p></details>)}
            </section>
            {task?.mode === 'smart' && <SmartDetails task={task} events={events} />}
          </div>

          <div className="column">
            <section className="card model-card">
              <div className="card-title"><span className="section-icon"><Activity size={17} /></span><h2>模型连接</h2></div>
              <div className="model-line">
                <strong>{model?.model ?? '未获取模型配置'}</strong>
                <span className={`status pill ${check?.ok ? 'succeeded' : model?.configured ? 'queued' : 'idle'}`}>
                  <i />{check?.ok ? '已连接' : model?.configured ? '待测试' : model ? '待配置' : '未知'}
                </span>
              </div>
              {check && <p className={check.ok ? 'success-text' : 'error-text'} role="status">{check.message}</p>}
              {!check && model && !model.configured && <p className="model-hint">在 <code>.env</code> 中填写 <code>{model.key_name}</code></p>}
              {!check && model?.configured && <p className="model-hint">{modeLabel[mode]} · {model.provider === 'deepseek' ? 'DeepSeek API' : 'OpenAI 兼容 API'}</p>}
            </section>

            <section className="card preview-card">
              <div className="card-title"><span className="section-icon"><PanelTop size={18} /></span><h2>浏览器预览</h2></div>
              <div className="preview-window">
                <div className="preview-bar"><span /><span /><span /><small>{screenshotStep ? `第 ${screenshotStep} 步截图` : '浏览器截图'}</small></div>
                {screenshotStep && task ? <a href={`/api/tasks/${task.id}/screenshots/${screenshotStep}`} target="_blank" rel="noreferrer">
                  <img alt={`浏览器第 ${screenshotStep} 步截图`} src={`/api/tasks/${task.id}/screenshots/${screenshotStep}`} />
                </a> : <div className="preview-empty"><span><ImageIcon size={23} strokeWidth={1.6} /></span><strong>暂无浏览器截图</strong>
                  <small>运行浏览器任务后查看页面截图</small></div>}
              </div>
              {shots.length > 0 && <div className="shot-list">
                {shots.map(event => <button key={event.id} className="button secondary" aria-pressed={event.data.step === screenshotStep}
                  onClick={() => setShot(event.data.step)}>第 {event.data.step} 步</button>)}
              </div>}
            </section>

            <section className="card recent-card">
              <div className="card-heading"><div className="card-title"><span className="section-icon"><History size={18} /></span><h2>最近任务</h2></div>
                <button className="text-button" onClick={() => navigate('history')}>查看全部 <ArrowUpRight size={15} /></button>
              </div>
              {historyError ? <p className="error-text">{historyError}</p> : <TaskRows tasks={tasks.slice(0, 4)} onSelect={select} />}
            </section>
          </div>
        </div>
      </div> : page === 'knowledge' ? <KnowledgePage bases={bases} refresh={refreshBases} />
        : page === 'evaluation' ? <EvaluationPage onOpenTask={select} />
          : page === 'integrations' ? <IntegrationsPage onOpenTask={select} /> : <div className="content">
        <section className="intro"><div className="intro-icon"><currentPage.icon size={22} /></div><div><h1>{currentPage.label}</h1>
          <p>查看已保存的任务状态、执行日志和结果。</p></div></section>
        <section className="card history-card">
          {historyError && <p className="error-text">{historyError}</p>}
          <TaskRows tasks={tasks} onSelect={select} full />
          {hasMore && <button className="button secondary more-button" onClick={moreHistory}>加载更多 <ArrowRight size={15} /></button>}
        </section>
      </div>}
    </main>
  </div>
}

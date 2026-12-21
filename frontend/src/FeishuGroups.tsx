import { useEffect, useState } from 'react'
import { request, statusLabel } from './api'
import type { Task } from './api'

const api = '/integrations/feishu/groups'
const names: Record<string, string> = { requirement: '需求变更', bug: 'Bug 反馈', progress: '测试进度', todo: '待办事项' }
type History = { task_id: string; status: Task['status']; created_at: string }
type Index = { groups: { key: string; label: string; verified: boolean }[]; history: History[]; demo_kb: boolean }
type GroupTask = {
  task: Task; start: string; end: string; pages: number; truncated: boolean; qa_id?: string; delivered_run?: string
  messages: { id: string; sent_at: string; text: string }[]
  items: { id: number; category: string; message: string; sent_at: string; quote: string; owner: string; deadline: string }[]
}
type Run = { id: string; status: Task['status']; created_at: string }
const post = (body: object): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })
const time = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })

export function FeishuGroups() {
  const [index, setIndex] = useState<Index>()
  const [group, setGroup] = useState('')
  const [period, setPeriod] = useState('24h')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [sendSummary, setSendSummary] = useState(false)
  const [active, setActive] = useState(() => new URLSearchParams(location.hash.split('?')[1]).get('groupTask') || '')
  const [detail, setDetail] = useState<GroupTask>()
  const [selected, setSelected] = useState<number[]>([])
  const [target, setTarget] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [useKnowledge, setUseKnowledge] = useState(false)
  const [sendReport, setSendReport] = useState(false)
  const [runs, setRuns] = useState<Run[]>([])
  const [issue, setIssue] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let mounted = true
    const refresh = async () => {
      try {
        const entry = await request<Index>(api)
        const task = active ? await request<GroupTask>(`${api}/tasks/${active}`) : undefined
        const executions = task?.qa_id ? await request<Run[]>(`/qa/${task.qa_id}/runs`) : []
        if (mounted) { setIndex(entry); setDetail(task); setRuns(executions) }
      } catch (error) { if (mounted) setIssue((error as Error).message) }
    }
    void refresh()
    const timer = window.setInterval(refresh, 2500)
    return () => { mounted = false; window.clearInterval(timer) }
  }, [active])

  useEffect(() => {
    function applyHash() {
      const params = new URLSearchParams(location.hash.split('?')[1])
      if (location.hash.startsWith('#integrations?') && params.has('groupTask')) {
        setActive(params.get('groupTask') || '')
      }
    }
    window.addEventListener('hashchange', applyHash)
    return () => window.removeEventListener('hashchange', applyHash)
  }, [])

  function open(id: string) {
    setActive(id); setDetail(undefined); setSelected([]); setConfirmed(false); setIssue(''); setNotice('')
  }

  async function perform(work: () => Promise<void>) {
    setBusy(true); setIssue(''); setNotice('')
    try { await work() } catch (error) { setIssue((error as Error).message) } finally { setBusy(false) }
  }

  return <section className="card platform-section" aria-label="飞书群消息">
    <div className="card-title"><h2>飞书群消息</h2></div>
    {!index?.groups.length ? <p>在本机 <code>.env</code> 的 <code>FEISHU_ALLOWED_CHAT_IDS</code> 填写专用群 ID 并重启服务。</p> :
      <form className="qa-editor" onSubmit={event => {
        event.preventDefault()
        void perform(async () => {
          const range = period === 'custom' ? { start: new Date(start + '+08:00').toISOString(), end: new Date(end + '+08:00').toISOString() } : {}
          const row = await request<Task>(`${api}/tasks`, post({ group: group || index.groups[0].key, period, send_to_group: sendSummary, ...range }))
          open(row.id)
        })
      }}>
        <label>授权群<select value={group || index.groups[0].key} onChange={event => setGroup(event.target.value)}>
          {index.groups.map(item => <option key={item.key} value={item.key}>{item.label}{item.verified ? ' · 已验证' : ' · 等待群内 @ 验证'}</option>)}
        </select></label>
        <label>消息范围<select value={period} onChange={event => setPeriod(event.target.value)}>
          <option value="24h">最近 24 小时</option><option value="7d">最近 7 天</option><option value="custom">自定义（北京时间）</option>
        </select></label>
        {period === 'custom' && <><label>开始时间<input type="datetime-local" value={start} required onChange={event => setStart(event.target.value)} /></label>
          <label>结束时间<input type="datetime-local" value={end} required onChange={event => setEnd(event.target.value)} /></label></>}
        <label className="qa-authorization"><input type="checkbox" checked={sendSummary} onChange={event => setSendSummary(event.target.checked)} />将总结和待办发送至所选授权群</label>
        <button type="submit" className="button primary" disabled={busy || !index.groups.find(item => item.key === (group || index.groups[0].key))?.verified}>整理群消息</button>
      </form>}
    <label className="qa-editor">群消息历史<select value={active} onChange={event => open(event.target.value)}>
      <option value="">选择历史</option>
      {index?.history.map(row => <option key={row.task_id} value={row.task_id}>{time(row.created_at)} · {statusLabel[row.status]} · {row.task_id.slice(0, 8)}</option>)}
    </select></label>
    {issue && <p className="error-text" role="alert">{issue}</p>}
    {notice && <p role="status">{notice}</p>}
    {detail && <>
      <p role="status">{statusLabel[detail.task.status]} · {time(detail.start)} 至 {time(detail.end)} · 读取 {detail.pages} 页</p>
      {detail.task.error && <p className="error-text">{detail.task.error}</p>}
      {detail.truncated && <p>达到读取上限，建议缩小时间范围。</p>}
      {detail.task.result && <p>{detail.task.result}</p>}
      <div className="artifact-list">{detail.task.files?.map(file => <a key={file.id} className="button secondary"
        href={`/api/tasks/${detail.task.id}/files/${file.id}`}>{file.name}</a>)}</div>
      <details><summary>群文本原文（{detail.messages.length} 条）</summary>
        {detail.messages.map(row => <p key={row.id}><strong>{row.id}</strong> · {time(row.sent_at)} · {row.text}</p>)}
      </details>
      {detail.items.map(item => <div className="qa-case" key={item.id}>
        <p><strong>{names[item.category]}</strong> · {item.message} · {time(item.sent_at)}</p>
        <p>{item.quote}</p><small>负责人 {item.owner || '未明确'} · 截止 {item.deadline || '未明确'}</small>
        {!detail.qa_id && ['requirement', 'bug'].includes(item.category) && <label className="qa-authorization">
          <input type="checkbox" checked={selected.includes(item.id)} onChange={event => {
            setSelected(old => event.target.checked ? [...old, item.id] : old.filter(id => id !== item.id)); setConfirmed(false)
          }} />转换为测试依据</label>}
      </div>)}
      {!detail.qa_id && detail.items.some(item => ['requirement', 'bug'].includes(item.category)) &&
        <form className="qa-editor" onSubmit={event => {
          event.preventDefault()
          void perform(async () => {
            const task = await request<Task>(`${api}/tasks/${detail.task.id}/qa`, post({
              target, item_ids: selected, authorized: confirmed, confirmed, use_knowledge: useKnowledge, send_report: sendReport,
            }))
            location.hash = `qa?task=${task.id}`
          })
        }}>
          <label>授权测试网址<input type="url" required value={target} onChange={event => { setTarget(event.target.value); setConfirmed(false) }} /></label>
          <label className="qa-authorization"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对所选测试依据，并授权只读探索此网址</label>
          {index?.demo_kb && <label className="qa-authorization"><input type="checkbox" checked={useKnowledge} onChange={event => setUseKnowledge(event.target.checked)} />检索已配置的演示知识库</label>}
          <label className="qa-authorization"><input type="checkbox" checked={sendReport} onChange={event => setSendReport(event.target.checked)} />人工确认执行后，将生成的报告自动发回原群</label>
          <button type="submit" className="button primary"
            disabled={busy || !confirmed || !selected.length || !['succeeded', 'partial'].includes(detail.task.status)}>确认依据并生成测试用例</button>
        </form>}
      {detail.qa_id && <div className="artifact-list"><a className="button secondary" href={`#qa?task=${detail.qa_id}`}>打开测试设计与执行确认</a>
        {runs.map(run => <div key={run.id}>
          <a className="button secondary" href={`#qa?task=${detail.qa_id}&run=${run.id}`}>运行 {run.id.slice(0, 8)} · {statusLabel[run.status]}</a>
          {['succeeded', 'partial', 'failed'].includes(run.status) && <button type="button" className="button secondary"
            disabled={busy || detail.delivered_run === run.id}
            onClick={() => void perform(async () => {
              await request(`${api}/tasks/${detail.task.id}/runs/${run.id}/deliver`, post({}))
              setNotice('报告已发送至原授权群。')
            })}>{detail.delivered_run === run.id ? '已发送至原群' : '发送报告至原群'}</button>}
        </div>)}
      </div>}
    </>}
  </section>
}

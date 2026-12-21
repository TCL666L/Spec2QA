import { Check, Download, FileSpreadsheet, FileText, Globe2, ListTree, LoaderCircle, X } from 'lucide-react'
import { isTerminal } from './api'
import type { AgentStatus, Task, TaskEvent } from './api'

export const agentNames = {
  planner: '规划', research: '检索', browser: '浏览', knowledge: '知识库检索', verifier: '核验', report: '报告',
} as const

const statusNames: Record<AgentStatus, string> = {
  running: '运行中', succeeded: '已完成', skipped: '已跳过', failed: '未完成', partial: '有缺口',
}
const verdictNames = { verified: '已核实', partial: '部分核实', unverified: '未核实' } as const

export function AgentStages({ task, events }: { task: Task; events: TaskEvent[] }) {
  const agents = events.filter(event => event.type === 'agent')
  const plan = events.filter(event => event.type === 'plan').at(-1)?.data
  const knowledge = plan ? plan.research === 'knowledge' : !!task.knowledge_base_id
  const names = Object.entries(agentNames).filter(([id]) => knowledge ? id !== 'research' && id !== 'browser' : id !== 'knowledge')
  return <ol className={'stage-list smart-stages' + (knowledge ? ' knowledge-stages' : '')} aria-label="多智能体执行状态">
    {names.map(([id, label], index) => {
      const latest = agents.filter(event => event.data.agent === id).at(-1)
      const state = latest?.data.status === 'running' && isTerminal(task.status) ? 'failed' : latest?.data.status
      const classes = { running: 'stage-current', succeeded: 'stage-done', failed: 'stage-failed', partial: 'stage-partial', skipped: '' }
      return <li key={id} className={state ? classes[state] : ''} aria-label={`${label}${state ? statusNames[state] : '等待'}`}>
        <span>{state === 'running' ? <LoaderCircle size={13} className="spin" /> : state === 'succeeded' ? <Check size={13} /> : state === 'failed' ? <X size={13} /> : state === 'skipped' ? '–' : index + 1}</span>
        <span className="agent-stage-label">{label}<small>{state ? statusNames[state] : '等待'}</small></span>
      </li>
    })}
  </ol>
}

export function SmartDetails({ task, events }: { task: Task; events: TaskEvent[] }) {
  const plan = events.filter(event => event.type === 'plan').at(-1)?.data ?? task.plan
  const sources = events.filter(event => event.type === 'sources').at(-1)?.data.sources ?? task.sources ?? []
  const check = events.filter(event => event.type === 'verification').at(-1)?.data ?? task.verification
  const files = events.filter(event => event.type === 'file').map(event => event.data)
  const artifacts = files.length ? files : task.files ?? []
  const byId = new Map(sources.map(source => [source.id, source]))
  const knowledge = plan?.research === 'knowledge'
  return <>
    <section className="card smart-card">
      <div className="card-title"><span className="section-icon"><ListTree size={17} /></span><h2>任务计划</h2></div>
      {plan ? <>
        <p>{plan.objective}</p>
        <ol className="smart-plan">{plan.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
        {plan.deliverables.length > 0 && <p className="muted">计划交付 {plan.deliverables.map(format => format === 'docx' ? 'Word' : 'Excel').join('、')}</p>}
      </> : <p className="empty-small">等待模型生成任务计划。</p>}
    </section>
    <section className="card smart-card">
      <div className="card-heading">
        <div className="card-title"><span className="section-icon"><Globe2 size={17} /></span><h2>来源与核验</h2></div>
        {check && <span className={`status pill ${check.status === 'verified' ? 'succeeded' : check.status === 'partial' ? 'partial' : 'failed'}`}><i />质量 {verdictNames[check.status]}</span>}
      </div>
      {check && <p>{check.summary}</p>}
      {check?.claims && check.claims.length > 0 && <div className="kb-citations">
        <h3>回答引用</h3>
        {check.claims.map((claim, index) => <div className="kb-citation" key={index}>
          <p>{claim.text}</p>
          {claim.citations.map((ref, position) => <blockquote key={position}>
            <strong>[{ref.source_id}] {byId.get(ref.source_id)?.title} · {byId.get(ref.source_id)?.locator}</strong>
            <span>{ref.quote}</span>
          </blockquote>)}
        </div>)}
      </div>}
      {sources.length ? <ul className="source-list">
        {sources.map(source => {
          const finding = check?.findings.find(item => item.source_id === source.id)
          if (source.kind === 'knowledge') return <li key={source.id}>
            <details className="kb-fragment">
              <summary>[{source.id}] {source.title} · {source.locator}</summary>
              {source.heading && <small>{source.heading}</small>}
              <small>余弦相似度 {source.score?.toFixed(3)}</small>
              <p>{source.summary}</p>
            </details>
          </li>
          return <li key={source.id}>
            <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>
            {finding && <span className="source-verdict">{verdictNames[finding.status]}</span>}
            <small>{source.kind === 'github' ? `GitHub · ${source.stars?.toLocaleString() ?? 'Star 未核实'} · ${source.license ?? '许可证未核实'} · ` : ''}{new Date(source.queried_at).toLocaleString('zh-CN')}</small>
            {finding?.core && <p>{finding.core}</p>}
          </li>
        })}
      </ul> : <p className="muted">{knowledge ? '暂无达到相关性阈值的知识库片段。' : plan?.research === 'none' ? '以用户提供的原文为依据。' : '暂无联网来源。'}</p>}
      {check && check.issues.length > 0 && <ul className="smart-plan">{check.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>}
    </section>
    <section className="card smart-card">
      <div className="card-title"><span className="section-icon"><Download size={17} /></span><h2>交付文件</h2></div>
      {artifacts.length ? <div className="artifact-list">{artifacts.map(file => <a key={file.id} className="button secondary"
        href={`/api/tasks/${task.id}/files/${file.id}`} download={file.name}>
        {file.format === 'docx' ? <FileText size={16} /> : <FileSpreadsheet size={16} />}{file.name}<Download size={14} />
      </a>)}</div> : <p className="empty-small">暂无可下载文件。</p>}
    </section>
  </>
}

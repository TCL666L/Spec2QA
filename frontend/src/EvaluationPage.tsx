import { useEffect, useState } from 'react'
import { QualityStudies } from './QualityStudies'
import { FlaskConical, Play } from 'lucide-react'
import { request, statusLabel } from './api'
import type { Status, Task } from './api'

interface Sample {
  id: string
  category: string
  kind: 'task' | 'claim' | 'scope'
  input: string
  expected: string
  reference: string[]
}

interface Dataset { version: string; sha256: string; samples: Sample[] }
interface ProductReview { task_id: string; prompt: string; version: number; origin: string; verdict: string }
interface Metric { passed?: number; total: number; value: number | null }
type Metrics = Record<string, Metric> & { unassessed: number }
interface Run {
  id: string
  label: string
  revision: string
  model: string
  status: 'running' | 'completed' | 'interrupted'
  dataset_sha256: string
  sample_ids: string[]
  total: number
  completed: number
  current: string | null
  error: string | null
  created_at: string
}

interface Result {
  sample: Sample
  quality: 'passed' | 'failed' | 'unassessed'
  execution?: Status | null
  task_id?: string | null
  duration_ms?: number | null
  elapsed_ms: number
  reason: string
  checks: { metric: string; label: string; passed: boolean; evidence: string }[]
  actual: { task?: Task; [key: string]: unknown }
  judge?: { status: string; model?: string; reason?: string; error?: string } | null
}

interface Detail extends Run {
  metrics: Metrics
  by_category: Record<string, Metrics>
  results: Result[]
}

const metricNames = [
  ['execution', '执行成功率'], ['quality', '质量通过率'], ['facts', '事实正确率'],
  ['citations', '引用正确率'], ['files', '文件交付成功率'], ['refusal', '正确拒答率'],
  ['average_ms', '平均任务耗时'],
] as const
const kindName = { task: '端到端', claim: '离线规则', scope: '范围集成' }
const qualityName = { passed: '通过', failed: '未通过', unassessed: '未评测' }
const qualityClass = { passed: 'succeeded', failed: 'failed', unassessed: 'queued' }
const runStatus = { running: '运行中', completed: '已完成', interrupted: '已中断' }
const metricText = (key: string, metric?: Metric) => metric?.value == null ? '—'
  : key === 'average_ms' ? `${(metric.value / 1000).toFixed(2)} 秒` : `${(metric.value * 100).toFixed(1)}%`

export function EvaluationPage({ onOpenTask }: { onOpenTask: (task: Task) => void }) {
  const [board, setBoard] = useState<'agent' | 'software'>('agent')
  const [productReviews, setProductReviews] = useState<ProductReview[]>()
  const [dataset, setDataset] = useState<Dataset>()
  const [history, setHistory] = useState<Run[]>([])
  const [runId, setRunId] = useState('')
  const [compareId, setCompareId] = useState('')
  const [detail, setDetail] = useState<Detail>()
  const [compare, setCompare] = useState<Detail>()
  const [label, setLabel] = useState('')
  const [starting, setStarting] = useState(false)
  const [issue, setIssue] = useState('')
  const [onlyBad, setOnlyBad] = useState(false)
  const [sampleId, setSampleId] = useState('')
  const [resultId, setResultId] = useState('')

  useEffect(() => {
    let mounted = true
    request<ProductReview[]>('/qa/reviews').then(rows => { if (mounted) setProductReviews(rows) })
      .catch(() => { if (mounted) setProductReviews(undefined) })
    return () => { mounted = false }
  }, [])

  useEffect(() => {
    let mounted = true
    Promise.all([request<Dataset>('/evaluation/dataset'), request<Run[]>('/evaluation/runs')]).then(([data, runs]) => {
      if (!mounted) return
      setDataset(data)
      setHistory(runs)
      setRunId(runs[0]?.id ?? '')
    }).catch((error: Error) => { if (mounted) setIssue(error.message) })
    return () => { mounted = false }
  }, [])

  useEffect(() => {
    setDetail(undefined)
    setResultId('')
    setCompareId('')
    if (!runId) return
    let mounted = true
    let completed = -1
    const stream = new EventSource(`/api/evaluation/runs/${runId}/events`)
    stream.onmessage = ({ data }) => {
      const progress = JSON.parse(data) as Run
      setHistory(rows => [progress, ...rows.filter(row => row.id !== progress.id)].sort((a, b) => b.created_at.localeCompare(a.created_at)))
      if (progress.completed !== completed || progress.status !== 'running') {
        completed = progress.completed
        request<Detail>('/evaluation/runs/' + runId).then(value => {
          if (mounted) setDetail(previous => previous && previous.completed > value.completed ? previous : value)
        }).catch((error: Error) => { if (mounted) setIssue(error.message) })
      }
      if (progress.status !== 'running') stream.close()
    }
    stream.onerror = () => { if (mounted) setIssue('评测进度连接中断，正在重新连接。') }
    stream.onopen = () => { if (mounted) setIssue('') }
    return () => { mounted = false; stream.close() }
  }, [runId])

  useEffect(() => {
    setCompare(undefined)
    if (!compareId) return
    let mounted = true
    request<Detail>('/evaluation/runs/' + compareId).then(value => { if (mounted) setCompare(value) })
      .catch((error: Error) => { if (mounted) setIssue(error.message) })
    return () => { mounted = false }
  }, [compareId])

  const busy = starting || history.some(run => run.status === 'running')
  const selected = dataset?.samples.find(sample => sample.id === sampleId)
  const header = history.find(run => run.id === runId)
  const candidates = detail ? history.filter(run => run.id !== detail.id && run.status === 'completed'
    && run.dataset_sha256 === detail.dataset_sha256 && run.sample_ids.join() === detail.sample_ids.join()) : []
  const result = detail?.results.find(row => row.sample.id === resultId)

  async function start(ids?: string[]) {
    setStarting(true)
    setIssue('')
    try {
      const run = await request<Run>('/evaluation/runs', {
        method: 'POST', body: JSON.stringify({ label: label.trim() || '评测运行', sample_ids: ids }),
      })
      setHistory(rows => [run, ...rows])
      setRunId(run.id)
    } catch (error) {
      setIssue((error as Error).message)
    } finally {
      setStarting(false)
    }
  }

  return <div className="content eval-page">
    <section className="intro"><span className="intro-icon"><FlaskConical size={24} /></span>
      <div><h1>质量评测</h1><p>用冻结的公开样本评测真实任务、核验证据并复查失败案例。</p></div></section>
    <div className="mode-tabs" aria-label="质量评测板块">
      <button type="button" aria-pressed={board === 'software'} onClick={() => setBoard('software')}>软件测试评测</button>
      <button type="button" aria-pressed={board === 'agent'} onClick={() => setBoard('agent')}>Agent 质量评测</button>
    </div>
    <QualityStudies board={board} />
    <div hidden={board !== 'agent'}>
    <section className="card qa-eval-entry"><div className="card-heading"><div className="card-title"><h2>测试设计成果评审</h2></div>
      <a className="button secondary" href="#qa">打开测试设计工作台</a></div>
      {productReviews?.length ? <details><summary>成果评审记录（{productReviews.length}）</summary><ul className="smart-plan">
        {productReviews.map(item => <li key={`${item.task_id}-${item.version}`}><a className="text-button" href={`#qa?task=${item.task_id}&version=${item.version}`}>{item.prompt.slice(0, 105)} · v{item.version}</a>
          <small> · {item.origin} · {({ acceptable: '评审通过', revise: '需要修订', human_review: '待人工评审' })[item.verdict] || item.verdict}</small></li>)}</ul></details>
        : <p className="empty-small">暂无测试成果评审记录。</p>}
    </section>
    {issue && <p className="error-text" role="alert">{issue}</p>}
    <div className="eval-grid">
      <section className="card">
        <div className="card-heading"><div className="card-title"><h2>评测数据集</h2></div>
          <span className="muted text-xs">{dataset ? `${dataset.version} · ${dataset.samples.length} 条` : '载入中'}</span></div>
        <div className="eval-controls">
          <input aria-label="运行名称" placeholder="运行名称（可选）" value={label} maxLength={45} onChange={e => setLabel(e.target.value)} />
          <button className="button primary" disabled={!dataset || busy} onClick={() => void start()}><Play size={14} />运行全部</button>
        </div>
        <div className="eval-list" aria-label="评测样本">
          {dataset?.samples.map(sample => <button className="eval-row" key={sample.id} aria-pressed={sampleId === sample.id}
            onClick={() => setSampleId(sample.id)}><span><strong>{sample.id}</strong><small>{sample.input}</small></span>
            <small>{kindName[sample.kind]}</small></button>)}
        </div>
        {selected && <div className="eval-inspect"><h3>{selected.id} · {selected.category}</h3>
          <p>{selected.input}</p><p><strong>预期结果</strong> {selected.expected}</p>
          <ul>{selected.reference.map(text => <li key={text}>{text}</li>)}</ul>
          <button className="button secondary" disabled={busy} onClick={() => void start([selected.id])}>运行此样本</button>
        </div>}
      </section>
      <section className="card">
        <div className="card-title"><h2>历史评测</h2></div>
        {!history.length && <p className="empty-small">暂无评测记录。</p>}
        <div className="eval-list eval-history">{history.map(run => <button className="eval-row" key={run.id}
          aria-pressed={runId === run.id} onClick={() => setRunId(run.id)}>
          <span><strong>{run.label}</strong><small>{new Date(run.created_at).toLocaleString('zh-CN')} · {run.completed}/{run.total}</small></span>
          <span className={`status pill ${run.status === 'completed' ? 'succeeded' : run.status === 'running' ? 'running' : 'partial'}`}>
            <i />{runStatus[run.status]}</span></button>)}</div>
        {header && <div className="eval-run-status" aria-live="polite">
          <p><strong>{header.label}</strong> · {runStatus[header.status]} · {header.completed}/{header.total}</p>
          <progress value={header.completed} max={header.total} aria-label="评测进度" />
          {header.current && <small>正在评测 {header.current}</small>}
          {header.error && <p className="error-text">{header.error}</p>}
          <small>{header.model} · 实现 {header.revision.slice(0, 10)}</small>
        </div>}
      </section>
    </div>
    {detail && <>
      <section className="card eval-section" aria-label="评测指标">
        <div className="card-heading"><div className="card-title"><h2>评测指标</h2></div>
          <label className="eval-compare">对照运行 <select aria-label="对照运行" value={compareId} onChange={e => setCompareId(e.target.value)}>
            <option value="">选择同一组样本的运行</option>{candidates.map(run => <option value={run.id} key={run.id}>{run.label}</option>)}
          </select></label></div>
        <p className="muted text-xs eval-note">未评测 {detail.metrics.unassessed} 条。执行者和独立评委使用同一模型配置，语义评分可能存在偏差。</p>
        <div className="eval-metrics">{metricNames.map(([key, name]) => {
          const metric = detail.metrics[key]
          return <div key={key}><span>{name}</span><strong>{metricText(key, metric)}</strong>
            <small>{metric?.total ? `${metric.passed ?? metric.total}${metric.passed === undefined ? ' 个任务' : ` / ${metric.total}`}` : '暂无数据'}</small>
            {compare && <small>{compare.label} {metricText(key, compare.metrics[key])}</small>}</div>
        })}</div>
        {!!Object.keys(detail.by_category).length && <div className="kb-table-wrap"><table className="kb-table eval-table">
          <thead><tr><th>能力模块</th><th>质量通过率</th><th>引用正确率</th><th>执行成功率</th></tr></thead>
          <tbody>{Object.entries(detail.by_category).map(([name, stats]) => <tr key={name}><td>{name}</td>
            <td>{metricText('quality', stats.quality)}</td><td>{metricText('citations', stats.citations)}</td>
            <td>{metricText('execution', stats.execution)}</td></tr>)}</tbody></table></div>}
      </section>
      <section className="card eval-section" aria-label="样本结果">
        <div className="card-heading"><div className="card-title"><h2>样本结果</h2></div>
          <label className="eval-filter"><input type="checkbox" checked={onlyBad} onChange={e => setOnlyBad(e.target.checked)} /> 仅看 Bad Case 和未评测</label></div>
        <div className="eval-list eval-results">{detail.results.filter(row => !onlyBad || row.quality !== 'passed').map(row => {
          const other = compare?.results.find(item => item.sample.id === row.sample.id)
          return <button className="eval-row" key={row.sample.id} aria-pressed={row.sample.id === resultId} onClick={() => setResultId(row.sample.id)}>
            <span><strong>{row.sample.id}</strong><small>{row.sample.category} · {kindName[row.sample.kind]}{other && ` · 对照 ${qualityName[other.quality]}`}</small></span>
            <span className={`status pill ${qualityClass[row.quality]}`}><i />{qualityName[row.quality]}</span>
          </button>
        })}</div>
        {result && <div className="eval-inspect" aria-label="样本详情">
          <div className="card-heading"><h3>{result.sample.id}</h3>{result.actual.task &&
            <button className="button secondary" onClick={() => onOpenTask(result.actual.task!)}>查看真实任务</button>}</div>
          <p><strong>任务执行</strong> {result.execution ? statusLabel[result.execution] : '未创建任务'} · <strong>质量评测</strong> {qualityName[result.quality]} · {((result.duration_ms ?? result.elapsed_ms) / 1000).toFixed(2)} 秒</p>
          {result.task_id && <p className="muted">任务 ID {result.task_id}</p>}
          <h4>实际输入</h4><p>{result.sample.input}</p>
          <h4>预期结果</h4><p>{result.sample.expected}</p>
          <h4>实际结果</h4><pre>{result.actual.task ? result.actual.task.result || result.actual.task.error || '无输出'
            : JSON.stringify(result.actual, null, 2)}</pre>
          {result.reason && <><h4>失败原因</h4><p className="error-text">{result.reason}</p></>}
          <h4>参考证据</h4><ul>{result.sample.reference.map(text => <li key={text}>{text}</li>)}</ul>
          <h4>评分依据</h4><ul>{result.checks.map((check, index) => <li key={`${check.label}-${index}`}>
            <strong>{check.passed ? '通过' : '未通过'}</strong> · {check.label}{check.evidence && <p>{check.evidence}</p>}</li>)}</ul>
          {result.judge && <p>模型评委 {result.judge.model || '未调用'} · {result.judge.reason || result.judge.error || '已记录'}</p>}
        </div>}
      </section>
    </>}
    </div>
  </div>
}

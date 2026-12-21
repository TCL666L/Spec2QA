import { useEffect, useState } from 'react'
import { request } from './api'

type Board = 'software' | 'agent'
type Metric = { passed: number; total: number; value: number | null }
type Row = { id: string; stage?: string; split?: string; expected?: string; input?: string; quality?: string; status?: string;
  reason?: string; classification?: string; environment?: string; run_id?: string; screenshots?: number[];
  checks?: unknown; actual?: unknown; elapsed_ms?: number; subject_ms?: number | null; judge_tokens?: number | null }
type Suite = 'frozen' | 'holdout'
type Study = { id: string; label: string; kind: Board; status: string; total: number; completed: number; suite?: Suite;
  dataset_sha256?: string; metrics: Record<string, Metric>; results?: Row[]; error?: string;
  token_summary?: Record<string, number | null>;
  evidence?: { run_id: string; target: string; diagnostics: { id: string; category: string; reason: string; screenshot?: number }[] }[] }

const metricName: Record<string, string> = {
  coverage: '需求覆盖', pass_rate: '用例通过', execution: '执行成功', blocked: '阻塞',
  detected: '缺陷检出', false_positive: '误报', regression: '回归通过', quality: '综合质量',
  completion: '任务完成', judged: '已评测', facts: '事实准确', citations: '引用正确', assertions: '预期值与必要操作保留率', real_execution: '真实执行',
  unassessed: '未评测', expected_refusal: '预期拒绝',
}

const formFields = {
  software: { normal: '正常版运行 ID', faulty: '缺陷版运行 ID', regression: '回归运行 ID（可选）' },
  agent: { login: '需求与用例任务 ID', login_version: '用例版本（可选）', holdout: '留出任务 ID',
    plan: '模型计划 ID', plan_run: '模型计划运行 ID', normal: '正常版运行 ID', faulty: '缺陷版运行 ID',
    invalid_plan: '错误计划拦截运行 ID（相关样本所需）' },
}

function showMetric(metric: Metric) {
  return metric.value == null ? '不适用' : `${(metric.value * 100).toFixed(1)}% · ${metric.passed}/${metric.total}`
}

export function QualityStudies({ board }: { board: Board }) {
  const [history, setHistory] = useState<Study[]>([])
  const [samples, setSamples] = useState<Row[]>([])
  const [suite, setSuite] = useState<Suite>('frozen')
  const [selected, setSelected] = useState<string[]>([])
  const [fields, setFields] = useState<Record<string, string>>({})
  const [label, setLabel] = useState('')
  const [active, setActive] = useState('')
  const [study, setStudy] = useState<Study>()
  const [compare, setCompare] = useState<Study>()
  const [bad, setBad] = useState(false)
  const [issue, setIssue] = useState('')
  const loadIndex = () => request<Study[]>('/quality/studies').then(setHistory)
  useEffect(() => {
    void loadIndex().catch(error => setIssue(error.message))
  }, [])
  useEffect(() => {
    let open = true
    void request<{ samples: Row[] }>(`/quality/dataset?suite=${suite}`).then(value => { if (open) setSamples(value.samples) })
      .catch(error => { if (open) setIssue(error.message) })
    return () => { open = false }
  }, [suite])
  useEffect(() => { setStudy(undefined); setCompare(undefined); setActive(''); setIssue('') }, [board])
  useEffect(() => {
    if (!active) return
    let open = true
    const refresh = () => request<Study>(`/quality/studies/${active}`).then(value => { if (open) setStudy(value) })
      .catch(error => { if (open) setIssue(error.message) })
    void refresh()
    const stream = new EventSource(`/api/quality/studies/${active}/events`)
    stream.onmessage = ({ data }) => {
      void refresh()
      if (JSON.parse(data).status !== 'running') { stream.close(); void loadIndex() }
    }
    return () => { open = false; stream.close() }
  }, [active])

  async function start() {
    setIssue('')
    try {
      const inputs = Object.fromEntries(Object.keys(formFields[board]).filter(key => fields[key]?.trim())
        .map(key => [key, key === 'login_version' ? Number(fields[key]) : fields[key].trim()]))
      const result = await request<Study>(`/quality/${board}`, { method: 'POST', body: JSON.stringify({
        label: label.trim() || (board === 'agent' ? 'Agent 质量评测' : '软件对照评测'), ...inputs,
        ...(board === 'agent' ? { suite, ...(selected.length ? { samples: selected } : {}) } : {}),
      }) })
      setActive(result.id); void loadIndex()
    } catch (error) { setIssue((error as Error).message) }
  }

  return <section className="card qa-section">
    <div className="card-title"><h2>{board === 'software' ? '软件测试评测' : 'Agent 扩展冻结集'}</h2></div>
    <div className="eval-controls">
      <select aria-label="质量评测历史" value={active} onChange={event => {
        setActive(event.target.value); setCompare(undefined)
      }}>
        <option value="">选择历史记录</option>
        {history.filter(row => row.kind === board).map(row => <option key={row.id} value={row.id}>{row.label} · {row.status}</option>)}
      </select>
      <select aria-label="对比历史评测" value={compare?.id || ''} onChange={event => {
        if (!event.target.value) { setCompare(undefined); return }
        void request<Study>(`/quality/studies/${event.target.value}`).then(setCompare).catch(error => setIssue(error.message))
      }}>
        <option value="">选择对照记录</option>
        {history.filter(row => row.kind === board && row.id !== active && (row.suite || 'frozen') === (study?.suite || 'frozen'))
          .map(row => <option key={row.id} value={row.id}>{row.label}</option>)}
      </select>
    </div>
    <details><summary>{board === 'software' ? '从真实运行创建软件对照' : '评测已有真实任务证据'}</summary>
      <div className="qa-editor">
        <label>评测名称<input value={label} onChange={event => setLabel(event.target.value)} /></label>
        {board === 'agent' && <label>评测数据集<select value={suite} onChange={event => {
          setSuite(event.target.value as Suite); setSelected([]); setSamples([])
        }}>
          <option value="frozen">原冻结集（13 条）</option><option value="holdout">独立留出集</option>
        </select></label>}
        {Object.entries(formFields[board]).map(([key, title]) => <label key={key}>{title}
          <input value={fields[key] || ''} onChange={event => setFields(old => ({ ...old, [key]: event.target.value }))} />
        </label>)}
        {board === 'agent' && <fieldset><legend>选择样本（未选时使用全部样本）</legend>
          {samples.map(sample => <label className="qa-authorization" key={sample.id}><input type="checkbox" checked={selected.includes(sample.id)}
            onChange={event => setSelected(old => event.target.checked ? [...old, sample.id] : old.filter(id => id !== sample.id))} />
            {sample.id} · {sample.input} {sample.split === 'holdout' && '· 留出'}</label>)}</fieldset>}
        <button className="button primary" disabled={study?.status === 'running'} onClick={() => void start()}>开始评测</button>
      </div>
    </details>
    {issue && <p className="error-text" role="alert">{issue}</p>}
    {study && <>
      <h3>{study.label}</h3><p role="status">进度 {study.completed}/{study.total} · {study.status}</p>
      {study.error && <p className="error-text">{study.error}</p>}
      <div className="eval-list">
        {Object.entries(study.metrics).map(([key, value]) => <div className="eval-row" key={key}>
          <span><strong>{metricName[key] || key}</strong><small>{showMetric(value)}</small></span>
          <span>{value.value !== null && <meter min={0} max={1} value={value.value} aria-label={metricName[key]} />}
            {compare?.metrics[key] && <small>对照 · {showMetric(compare.metrics[key])}
              {compare.metrics[key].value !== null && <meter min={0} max={1} value={compare.metrics[key].value} aria-label={`对照 ${metricName[key]}`} />}
            </small>}</span></div>)}
      </div>
      {study.token_summary && <p>计划模型 Token {study.token_summary.model_plan ?? '暂无'} · 评委 Token {study.token_summary.judge} · {study.token_summary.judge_samples} 条有记录</p>}
      {study.status !== 'running' && <div className="artifact-list">
        <a className="button secondary" href={`/api/quality/studies/${study.id}/report/docx`}>下载 Word 评测报告</a>
        <a className="button secondary" href={`/api/quality/studies/${study.id}/report/xlsx`}>下载 Excel 评测明细</a></div>}
      <label><input type="checkbox" checked={bad} onChange={event => setBad(event.target.checked)} /> 只看问题样本</label>
      {(study.results || []).filter(row => !bad || (row.quality || row.status) !== 'passed').map((row, index) =>
        <details className="qa-case" key={`${row.id}-${index}`}><summary>{row.id} · {row.environment || row.stage} · {row.quality || row.status}</summary>
          {row.expected && <p>预期依据 · {row.expected}</p>}
          <p>{row.reason} {row.classification} {row.subject_ms != null && `· 执行 ${row.subject_ms} ms`}
            {row.elapsed_ms !== undefined && `· 评审 ${row.elapsed_ms} ms`}</p>
          <pre className="qa-script">{JSON.stringify(row.actual ?? row.checks, null, 2)}</pre>
          {row.screenshots?.map(step => <a key={step} className="button secondary" href={`/api/tasks/${row.run_id}/screenshots/${step}`} target="_blank" rel="noreferrer">截图 {step}</a>)}
        </details>)}
      {study.evidence?.flatMap(item => item.diagnostics.map(diag => <details className="qa-case" key={`${item.run_id}-${diag.id}`}>
        <summary>{diag.id} · {diag.category}</summary><p>{diag.reason}</p>
        {diag.screenshot && <a href={`/api/tasks/${item.run_id}/screenshots/${diag.screenshot}`} target="_blank" rel="noreferrer">浏览器证据</a>}
      </details>))}
    </>}
  </section>
}

import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { BookOpenText, Database, FileText, Plus, Trash2, Upload } from 'lucide-react'
import { request } from './api'
import type { KnowledgeBase, KnowledgeDetails } from './api'

const status = { ready: '已索引', processing: '处理中', failed: '处理失败', deleting: '删除中' }

export function KnowledgePage({ bases, refresh }: { bases: KnowledgeBase[]; refresh: () => Promise<void> }) {
  const [selected, setSelected] = useState('')
  const [name, setName] = useState('')
  const [detail, setDetail] = useState<KnowledgeDetails>()
  const [issue, setIssue] = useState('')
  const [busy, setBusy] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const base = bases.find(item => item.id === selected) ?? bases[0]
  const id = base?.id
  const route = '/knowledge-bases/' + id

  useEffect(() => {
    setDetail(undefined)
    if (!id) return
    let ignore = false
    async function read() {
      try {
        const value = await request<KnowledgeDetails>(route)
        if (!ignore) setDetail(value)
      } catch (error) {
        if (!ignore) setIssue((error as Error).message)
      }
    }
    void read()
    const timer = window.setInterval(read, 1400)
    return () => { ignore = true; window.clearInterval(timer) }
  }, [id, route])

  async function create(event: FormEvent) {
    event.preventDefault()
    if (!name.trim() || busy) return
    setBusy(true)
    setIssue('')
    try {
      const created = await request<KnowledgeBase>('/knowledge-bases', { method: 'POST', body: JSON.stringify({ name }) })
      await refresh()
      setSelected(created.id)
      setName('')
    } catch (error) {
      setIssue((error as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function upload(file: File) {
    if (!id || busy) return
    setBusy(true)
    setIssue('')
    try {
      const query = new URLSearchParams({ filename: file.name })
      await request(route + '/documents?' + query, {
        method: 'POST', body: file, headers: { 'Content-Type': 'application/octet-stream' },
      })
      setDetail(await request(route))
    } catch (error) {
      setIssue((error as Error).message)
    } finally {
      if (picker.current) picker.current.value = ''
      setBusy(false)
    }
  }

  async function remove(doc?: { id: string; filename: string }) {
    if (!id || busy || !window.confirm('删除「' + (doc?.filename ?? base?.name) + '」和对应向量索引？历史任务中的引用快照仍会保留。')) return
    setBusy(true)
    setIssue('')
    try {
      await request(route + (doc ? '/documents/' + doc.id : ''), { method: 'DELETE' })
      if (doc) setDetail(await request(route))
      else setSelected('')
      await refresh()
    } catch (error) {
      setIssue((error as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return <div className="content">
    <section className="intro"><span className="intro-icon"><BookOpenText size={23} /></span>
      <div><h1>知识库</h1><p>管理可用于问答和报告的文档。</p></div>
    </section>
    {issue && <p className="error-text kb-error" role="alert">{issue}</p>}
    <div className="kb-layout">
      <section className="card">
        <div className="card-title"><span className="section-icon"><Database size={17} /></span><h2>我的知识库</h2></div>
        <form className="kb-create" onSubmit={create}>
          <input aria-label="知识库名称" placeholder="输入知识库名称" value={name} maxLength={80} onChange={event => setName(event.target.value)} />
          <button className="button primary" disabled={busy || !name.trim()}><Plus size={15} /> 创建知识库</button>
        </form>
        <div className="kb-list">{bases.map(item =>
          <button type="button" key={item.id} aria-pressed={item.id === id} onClick={() => setSelected(item.id)}>
            <BookOpenText size={17} /><span>{item.name}</span>
          </button>
        )}</div>
      </section>
      <section className="card">
        {base ? <>
          <div className="card-heading kb-header">
            <div className="card-title"><span className="section-icon"><FileText size={17} /></span><h2>{base.name}</h2></div>
            <button type="button" className="button secondary" disabled={busy} onClick={() => void remove()}><Trash2 size={15} /> 删除知识库</button>
          </div>
          <div className="kb-upload">
            <div><p>PDF、DOCX、TXT、MD、XLSX · 单文件最多 10 MiB · 每库最多 30 份</p>
              <small>PDF 需包含可提取文字，扫描件暂不支持 OCR。</small></div>
            <input ref={picker} type="file" hidden aria-label="选择上传文档" accept=".pdf,.docx,.txt,.md,.xlsx"
              onChange={event => { const file = event.target.files?.[0]; if (file) void upload(file) }} />
            <button className="button primary" type="button" disabled={busy} onClick={() => picker.current?.click()}><Upload size={15} /> 上传文档</button>
          </div>
          {detail && <p className="kb-index">{detail.model} · {detail.vector_count} 个向量{detail.dimensions ? ' · ' + detail.dimensions + ' 维' : ''}</p>}
          {detail?.documents.length ? <div className="kb-table-wrap"><table className="kb-table">
            <thead><tr><th>文件名称</th><th>大小</th><th>处理状态</th><th>片段</th><th>操作</th></tr></thead>
            <tbody>{detail.documents.map(doc => <tr key={doc.id}>
              <td><strong>{doc.filename}</strong>{doc.error && <small className="error-text">{doc.error}</small>}</td>
              <td>{Math.max(1, Math.round(doc.size / 1024))} KB</td>
              <td><span className={'status pill ' + ({ ready: 'succeeded', processing: 'running', failed: 'failed', deleting: 'queued' }[doc.status])}><i />{status[doc.status]}</span></td>
              <td>{doc.chunk_count}</td><td><button type="button" className="text-button" disabled={busy || doc.status === 'processing'}
                aria-label={'删除 ' + doc.filename} onClick={() => void remove(doc)}><Trash2 size={15} /> 删除</button></td>
            </tr>)}</tbody>
          </table></div> : <p className="empty-small">{detail ? '暂无文档。' : '正在读取文档与向量索引。'}</p>}
        </> : <p className="empty-small">创建知识库后即可上传文档。</p>}
      </section>
    </div>
  </div>
}

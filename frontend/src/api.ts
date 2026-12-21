export type Mode = 'chat' | 'browser' | 'smart'
export type Status = 'queued' | 'running' | 'succeeded' | 'partial' | 'failed'
export type AgentStatus = 'running' | 'succeeded' | 'partial' | 'failed' | 'skipped'
export type DeliveryState = 'pending' | 'sent' | 'partial' | 'failed' | 'interrupted' | 'local'
type Verdict = 'verified' | 'partial' | 'unverified'

export interface Plan {
  objective: string
  steps: string[]
  research: 'none' | 'github' | 'web' | 'knowledge'
  search_queries: string[]
  deliverables: ('docx' | 'xlsx')[]
}

export interface Source {
  id: string
  kind: 'github' | 'web' | 'search' | 'knowledge'
  title: string
  url: string
  queried_at: string
  stars?: number | null
  license?: string | null
  locator?: string
  summary?: string
  heading?: string
  score?: number
}

export interface Verification {
  status: Verdict
  summary: string
  issues: string[]
  findings: { source_id: string; status: Verdict; core: string; scenario: string; note: string }[]
  claims?: { text: string; citations: { source_id: string; quote: string }[] }[]
}

export interface KnowledgeBase {
  id: string
  name: string
  document_count: number
  chunk_count: number
}

export interface KnowledgeDocument {
  id: string
  knowledge_base_id: string
  filename: string
  size: number
  status: 'processing' | 'ready' | 'failed' | 'deleting'
  chunk_count: number
  error?: string | null
}

export interface KnowledgeDetails {
  documents: KnowledgeDocument[]
  model: string
  vector_count: number
  dimensions: number
}

export interface FileInfo {
  id: string
  format: 'docx' | 'xlsx'
  name: string
  size: number
}

export interface Task {
  id: string
  prompt: string
  mode: Mode | 'qa' | 'qa_run' | 'feishu_group'
  channel: 'web' | 'dingtalk' | 'feishu'
  status: Status
  created_at: string
  updated_at: string
  result?: string | null
  error?: string | null
  plan?: Plan | null
  sources?: Source[]
  verification?: Verification | null
  files?: FileInfo[]
  knowledge_base_id?: string | null
  document_id?: string | null
  platform_delivery?: { state: DeliveryState; error?: string | null } | null
}

export type TaskEvent = { id: number; created_at: string } & (
  | { type: 'status'; data: { status: Status; result?: string | null; error?: string | null } }
  | { type: 'step'; data: { stage: string; message: string } }
  | { type: 'browser'; data: { step?: number; message?: string; action?: string; case_id?: string; op?: string; actual?: string; status?: string } }
  | { type: 'token'; data: { text: string } }
  | { type: 'screenshot'; data: { step: number } }
  | { type: 'agent'; data: { agent: string; status: AgentStatus; message: string } }
  | { type: 'tool'; data: { agent: string; tool: string; status: AgentStatus; message: string; model?: string; url?: string } }
  | { type: 'plan'; data: Plan }
  | { type: 'sources'; data: { sources: Source[] } }
  | { type: 'verification'; data: Verification }
  | { type: 'file'; data: FileInfo }
  | { type: 'platform'; data: { state: DeliveryState; message: string } }
)

export type Models = Record<Mode, { configured: boolean; model: string; key_name: string; provider: string }>

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options?.headers },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : `服务返回 HTTP ${response.status}`)
  }
  if (response.status === 204) return undefined as T
  return response.json()
}

export const modeLabel: Record<Task['mode'], string> = { chat: '普通对话', browser: '浏览器任务', smart: '智能任务', qa: '测试设计', qa_run: '功能测试', feishu_group: '飞书群消息' }
export const channelLabel: Record<Task['channel'], string> = { web: 'Web', feishu: '飞书', dingtalk: '钉钉' }
export const deliveryLabel: Record<DeliveryState, string> = {
  pending: '等待发送', sent: '已送达', partial: '部分送达', failed: '发送失败', interrupted: '发送中断', local: '仅工作台',
}
export const statusLabel: Record<Status, string> = {
  queued: '排队中', running: '运行中', succeeded: '已完成', partial: '部分完成', failed: '失败',
}
export const isTerminal = (status: Status) => status === 'succeeded' || status === 'partial' || status === 'failed'
export const formatTime = (time: string) => new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
}).format(new Date(time))

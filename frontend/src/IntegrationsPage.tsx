import { useEffect, useState } from 'react'
import { Cable, ChevronRight, MessageSquare } from 'lucide-react'
import { channelLabel, deliveryLabel, modeLabel, request, statusLabel } from './api'
import type { DeliveryState, Task } from './api'
import { FeishuGroups } from './FeishuGroups'

interface Platform {
  platform: 'feishu' | 'dingtalk'
  configured: boolean
  enabled: boolean
  state: 'unconfigured' | 'disabled' | 'connecting' | 'connected' | 'reconnecting' | 'error' | 'unsupported'
  bot_name: string | null
  error: string | null
  updated_at?: string
  allowed_users?: number
  allowed_chats?: number
  demo_kb_enabled?: boolean
  counts?: { accepted: number; duplicate: number; ignored: number; limited: number }
}

interface Details { platforms: Platform[]; recent: (Task & { delivery_state: DeliveryState })[] }

const labels: Record<Platform['state'], string> = {
  unconfigured: '未配置', disabled: '已停用', connecting: '连接中', connected: '已连接',
  reconnecting: '重连中', error: '连接失败', unsupported: '待接入',
}

export function IntegrationsPage({ onOpenTask }: { onOpenTask: (task: Task) => void }) {
  const [details, setDetails] = useState<Details>()
  const [issue, setIssue] = useState('')

  useEffect(() => {
    let mounted = true
    async function refresh() {
      try {
        const result = await request<Details>('/integrations')
        if (mounted) { setDetails(result); setIssue('') }
      } catch (error) {
        if (mounted) setIssue((error as Error).message)
      }
    }
    void refresh()
    const timer = window.setInterval(refresh, 3000)
    return () => { mounted = false; window.clearInterval(timer) }
  }, [])

  return <div className="content platform-page">
    <section className="intro"><span className="intro-icon"><Cable size={23} /></span>
      <div><h1>平台接入</h1><p>查看办公机器人的连接状态、授权范围和任务交付记录。</p></div></section>
    {issue && <p className="error-text" role="alert">{issue}</p>}
    <div className="platform-grid">
      {details?.platforms.map(platform => <section className="card platform-card" key={platform.platform} aria-label={channelLabel[platform.platform]}>
        <div className="card-heading"><div className="card-title"><span className="section-icon"><MessageSquare size={16} /></span>
          <h2>{channelLabel[platform.platform]}</h2></div>
          <span className={`status pill ${platform.state === 'connected' ? 'succeeded' : platform.state === 'error' ? 'failed' : platform.enabled ? 'queued' : 'idle'}`}>
            <i />{labels[platform.state]}</span></div>
        {platform.bot_name && <p>机器人 {platform.bot_name}</p>}
        {platform.error && <p className="error-text">{platform.error}</p>}
        {platform.platform === 'feishu' && <>
          <p className="muted">官方长连接 · 凭证{platform.configured ? '已配置' : '待配置'} · 演示知识库{platform.demo_kb_enabled ? '已配置' : '未配置'}</p>
          <p>已允许 {platform.allowed_users ?? 0} 位用户、{platform.allowed_chats ?? 0} 个群聊。</p>
          {platform.counts && platform.enabled && <small>本次启动已接收 {platform.counts.accepted} 条 · 已过滤 {platform.counts.ignored} 条</small>}
        </>}
        {platform.platform === 'dingtalk' && <p className="muted">本阶段接入飞书。钉钉入口已预留。</p>}
      </section>)}
    </div>
    <FeishuGroups />
    <section className="card platform-section"><div className="card-title"><h2>最近平台任务</h2></div>
      {details?.recent.length ? <div className="task-rows">{details.recent.map(task => <button key={task.id} className="task-row" onClick={() => onOpenTask(task)}>
        <span className="task-row-text"><strong>{task.prompt}</strong><small>{channelLabel[task.channel]} · {modeLabel[task.mode]} · {new Date(task.created_at).toLocaleString('zh-CN')}</small></span>
        <span className={`status pill ${task.status}`}><i />{statusLabel[task.status]}</span>
        <small>{deliveryLabel[task.delivery_state]}</small><ChevronRight size={15} /></button>)}</div>
        : <p className="empty-small">{details ? '暂无平台任务。' : '正在获取平台状态。'}</p>}
    </section>
    <section className="card platform-section"><div className="card-title"><h2>配置飞书</h2></div>
      <ol className="smart-plan"><li>在飞书开放平台创建企业自建应用并添加机器人。</li>
        <li>群整理需要接收 @ 机器人消息和读取群历史权限。机器人须在测试群内。</li>
        <li>将凭证和允许名单填写到项目的 <code>.env</code>，设置 <code>FEISHU_ENABLED=true</code> 并重启。</li>
        <li>选择使用长连接接收 <code>im.message.receive_v1</code> 事件，发布到指定可用范围。</li></ol>
      <p className="platform-guide">完整步骤见项目中的 <code>docs/PLATFORM_SETUP.md</code>。<a className="text-button" href="https://open.feishu.cn/app" target="_blank" rel="noreferrer">打开飞书开放平台</a></p>
    </section>
  </div>
}

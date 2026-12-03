import type { Dictionary } from './types'

/** Chinese UI text for the shell area; keys are the English source strings. */
export const Shell: Dictionary = {
  'Another reviewer committed first (server version {version}). Your draft is kept — compare, then re-apply.': '另一位审核员已先提交（服务器版本 {version}）。草稿已保留——请比对后重新应用。',
  'Your review lease was lost. The draft is kept; re-claim the paper to submit it.': '您的审核租约已失效。草稿已保留；请重新领单后再提交。',
  'This paper is leased by another reviewer{until}. You can still browse.': '这篇文献正由另一位审核员持有{until}。您仍可浏览。',
  ' until {time}': '（至 {time}）',
  'Offline — the decision is queued locally ({message}). Refresh-safe draft kept.': '离线——该决定已在本地排队（{message}）。草稿已保留，刷新不丢失。',
  'Language': '语言',
  'Session: connecting…': '会话：连接中…',
  'Session: offline ({error})': '会话：离线（{error}）',
  'Session: {mode} · {name} ({id})': '会话：{mode} · {name}（{id}）',
  'Projects': '项目',
  'Project': '项目',
  'Open sidebar': '打开侧栏',
  'Collapse sidebar': '收起侧栏',
  'Close sidebar': '关闭侧栏',
  'Workspace navigation': '工作区导航',
  'Review progress': '审核进度',
  'Loading workspace…': '正在加载工作区…',
  'Select a paper to review its entries.': '请选择一篇文献以审核条目。',
  'Breadcrumb': '面包屑',
  // frozen statuses (shell/StatusChip)
  'pending': '待审',
  'verified': '已通过',
  'flagged': '已标记',
  'rejected': '已拒绝',
  // counts line (shell/StatusChip)
  '{n} entries': '{n} 条目',
  '{n} pending': '{n} 待审',
  '{n} verified': '{n} 已通过',
  '{n} flagged': '{n} 已标记',
  '{n} rejected': '{n} 已拒绝',
}

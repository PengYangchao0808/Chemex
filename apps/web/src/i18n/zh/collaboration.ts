import type { Dictionary } from './types'

/**
 * Chinese UI text for the collaboration area; keys are the English source strings.
 *
 * Covers `collaboration/**` (bar, lease roster, 409 comparison, chemistry retry,
 * the collaboration hook) plus the descriptive strings `adapters/cloud` hands to
 * the UI (`describeProgress`, `describePatch`, the local lease-expiry and live
 * transport messages, the public-workspace import refusal).
 */
export const Collaboration: Dictionary = {
  // CollaborationBar · level and progress
  'L1 · project': 'L1 · 项目',
  'L2 · papers': 'L2 · 论文',
  'L3 · entries': 'L3 · 条目',
  'L4 · review': 'L4 · 审核',
  '{n} pending': '{n} 待审',
  '{n} verified': '{n} 已通过',
  '{n} flagged': '{n} 已标记',
  '{n} rejected': '{n} 已拒绝',
  '{n} reviewer': '{n} 位审核者',
  '{n} reviewers': '{n} 位审核者',
  'collaboration aggregate unavailable — plain counts only': '协作汇总不可用——仅显示普通计数',
  'collaboration aggregate failed: {error}': '协作汇总加载失败：{error}',
  'this deployment does not serve the collaboration aggregate (W3-A alignment pending)': '此部署未提供协作汇总（W3-A 对齐待定）',
  'Retry': '重试',

  // CollaborationBar · live channel
  'live: idle': '实时：空闲',
  'live: connecting': '实时：连接中',
  'live: open': '实时：已连接',
  'live: reconnecting': '实时：重连中',
  'live: resyncing': '实时：重新同步中',
  'live: closed': '实时：已关闭',
  ' (attempt {n})': '（第 {n} 次）',
  ' · after_seq {n}': ' · 已应用序号 {n}',
  'the live connection closed': '实时连接已关闭',
  'the live connection errored': '实时连接出错',
  'Live resync: the paper snapshot was refreshed. Your card, draft and zoom are untouched.': '实时重新同步：论文快照已刷新。你的卡片、草稿和缩放均未改动。',

  // Paper lease roster (L2)
  'Paper leases': '论文租约',
  'free': '空闲',
  'unknown': '未知',
  '{verified}/{total} verified': '{verified}/{total} 已通过',

  // CollaborationBar · L4 lease line
  'you hold this paper': '你持有此论文',
  'TTL {n}s': '剩余时间 {n}s',
  'other reviewer holds this paper — read-only（{name}）': '他人持有此论文——只读（{name}）',
  'another reviewer': '另一位审核者',
  'browsing and evidence stay available; decisions are disabled': '仍可浏览和查看证据；决策已禁用',
  'lease lost — submissions stopped, re-claim the paper': '租约已丢失——已停止提交，请重新领单',
  'The review lease expired locally — re-claim the paper to submit.': '审核租约已在本地过期——请重新领单后再提交。',
  'no lease yet · {lease}': '尚无租约 · {lease}',
  'no lease information': '暂无租约信息',
  'you hold this paper until {time}': '你持有此论文，至 {time}',
  '{name} holds this paper until {time}': '{name} 持有此论文，至 {time}',
  'free to review': '可自由审核',
  'Reload this card': '重新加载此卡片',
  'Dismiss': '忽略',

  // PatchRow
  'Paper patch…': '论文补丁…',
  'Save for local apply-patch': '保存以供本地 apply-patch 使用',
  '{n} event': '{n} 个事件',
  '{n} events': '{n} 个事件',
  '{events} · publication {id} · exported {at}': '{events} · 发布 {id} · 导出于 {at}',

  // ConflictCompare (409)
  'Version conflict': '版本冲突',
  'Version conflict · your draft was kept': '版本冲突 · 已保留你的草稿',
  'nothing was overwritten': '未覆盖任何内容',
  'Local version (unsubmitted draft)': '本地版本（未提交草稿）',
  'Server version': '服务器版本',
  'operation: {operation}': '操作：{operation}',
  'expected_version: {version}': 'expected_version：{version}',
  'version: {version}': '版本：{version}',
  'status: {status}': '状态：{status}',
  'last_decision: {decision}': '最近决策：{decision}',
  'loading…': '加载中…',
  'none': '无',
  'Keep my draft (retry later)': '保留我的草稿（稍后重试）',
  'Discard local draft · reload server image': '丢弃本地草稿 · 重新加载服务器版本',
  'Re-apply on v{version}': '在 v{version} 上重新应用',
  'No review lease — re-claim the paper, then compare again.': '无审核租约——请重新领单后再比较。',

  // ChemistryRetryBanner
  'chemistry service unavailable ({operation}) — your unsubmitted edit draft is kept.': '化学服务不可用（{operation}）——你未提交的编辑草稿已保留。',
  'Retry this operation': '重试此操作',

  // cloudEditorSlot · submit refusals
  'The structure editor lost its card context; reopen it from the card.': '结构编辑器已失去卡片上下文；请从卡片重新打开。',
  'No review lease on this paper — re-claim it before saving a structure.': '此论文无审核租约——请先重新领单再保存结构。',

  // CloudAdapter · client-side refusals
  'The public workspace does not accept V1 packages: import locally, then publish a release.': '公共工作区不接受 V1 包：请先在本地导入，再发布版本。',
}

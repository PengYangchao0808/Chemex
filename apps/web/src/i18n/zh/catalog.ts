import type { Dictionary } from './types'

/** Chinese UI text for the catalog area; keys are the English source strings. */
export const Catalog: Dictionary = {
  // L1 — ProjectCatalog
  '{n} papers': '{n} 篇文献',
  'Loading projects…': '正在加载项目…',
  'Could not read the project list: {error}': '无法读取项目列表：{error}',
  'No projects in this workspace yet.': '此工作区尚无项目。',
  // L2 — PaperCatalog
  'Papers': '文献',
  'Paper filters': '文献筛选',
  'DOI / title': 'DOI / 标题',
  'Year': '年份',
  'Journal': '期刊',
  'Corresponding author': '通讯作者',
  'Status': '状态',
  'any': '不限',
  'Loading papers…': '正在加载文献…',
  'Could not read papers: {error}': '无法读取文献：{error}',
  'No paper matches these filters.': '没有符合当前筛选条件的文献。',
  'no DOI': '无 DOI',
  // L3 — ReactionCatalog
  'Entries': '条目',
  'Catalogue view': '目录视图',
  'Thumbnails': '缩略图',
  'Compact table': '紧凑表格',
  'Entry filters': '条目筛选',
  'Abnormal only': '仅显示异常',
  'Loading entries…': '正在加载条目…',
  'Could not read entries: {error}': '无法读取条目：{error}',
  'No entry matches these filters.': '没有符合当前筛选条件的条目。',
  'ungrouped': '未分组',
  '{n} flags': '{n} 项标记',
  'Entry': '条目',
  'Flags': '标记',
  'Version': '版本',
  'Updated': '更新时间',
  'Core conditions': '核心条件',
  'Yield': '产率',
  'Result': '结果',
  'Status / abnormalities': '状态 / 异常',
  'Conditions not reported': '未报告条件',
  'Yield not reported': '未报告产率',
  // shared
  'Retry': '重试',
  // ReactionThumb
  'structure unresolved': '结构未解析',
  'no molblock in the migrated entry': '迁移条目中无 molblock',
  'render failed': '渲染失败',
  'Scheme for entry {label}: {smiles}': '条目 {label} 的反应式：{smiles}',
  'Scheme for entry {label}': '条目 {label} 的反应式',
}

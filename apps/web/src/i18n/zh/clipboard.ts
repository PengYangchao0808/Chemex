import type { Dictionary } from './types'

/**
 * Chinese UI text for the clipboard text channel; keys are the English source strings.
 *
 * These are the `reason` lines the classifier explains a miss with and the
 * `ClipboardTextError` / `PasteStructureError` messages a toast shows.
 */
export const Clipboard: Dictionary = {
  // classify.ts · reasons
  'clipboard text is empty': '剪贴板文本为空',
  'text is not CDXML, a V2000/V3000 Molfile or a SMILES string': '文本不是 CDXML、V2000/V3000 Molfile 或 SMILES 字符串',
  'CDXML document element found': '发现 CDXML 文档元素',
  'XML document, but its root is not CDXML': 'XML 文档，但根元素不是 CDXML',
  'V2000 counts line': 'V2000 计数行',
  'V3000 counts line with a M  V30 CTAB block': 'V3000 计数行且含 M  V30 CTAB 块',
  'SMILES-shaped text (server re-parses with RDKit)': 'SMILES 形态文本（服务器将用 RDKit 重新解析）',

  // usePasteStructure.ts
  'paste event carries no text/plain data': '粘贴事件不含 text/plain 数据',

  // copyStructureAsText.ts
  'structure carries no canonical_smiles to copy': '结构没有可复制的 canonical_smiles',
  'structure carries no molblock_v3000 to copy': '结构没有可复制的 molblock_v3000',
  'navigator.clipboard.writeText is unavailable (requires a secure context and clipboard permission)': 'navigator.clipboard.writeText 不可用（需要安全上下文和剪贴板权限）',
  'clipboard write rejected: {reason}': '剪贴板写入被拒绝：{reason}',
}

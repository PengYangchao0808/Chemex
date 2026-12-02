import type { Dictionary } from './types'

/**
 * Chinese UI text for the editor area; keys are the English source strings.
 *
 * Covers `editor/**`: the Ketcher dialog, the editor slot (paste / OCSR entry),
 * the server-side preview pane, the mount hook and the non-React helpers whose
 * messages reach the reviewer (`errors` via `describeEditorError`, `structureEdit`,
 * `loadCandidate`).
 */
export const Editor: Dictionary = {
  // StructureEditorDialog · banners and status line
  'Loaded a candidate from the {source} flow —review it before saving.': '已从{source}流程加载候选——保存前请先审核。',
  'Loaded a candidate from the {source} flow — review it before saving.': '已从{source}流程加载候选——保存前请先审核。',
  'Draft restored from this session. It is not saved until you press “Save structure”': '已从本次会话恢复草稿。按“保存结构”前不会保存',
  'participant {id}': '参与者 {id}',
  'no participant focused': '未聚焦参与者',
  'card v{version}': '卡片 v{version}',
  'draft kept': '草稿已保留',
  'no draft': '无草稿',
  'cites': '引用',
  'no evidence cited — the save will be refused': '未引用证据——保存将被拒绝',
  'This card moved to v{version} while you were drawing. Your draft is kept — reload the server structure to compare, or save again to retry against the new version.': '绘制期间此卡片已更新至 v{version}。草稿已保留——可重新加载服务器结构进行对比，或再次保存以针对新版本重试。',
  'parsed: {structure}': '已解析：{structure}',

  // StructureEditorDialog · canvas pane and footer
  'Structure editor': '结构编辑器',
  'Editing': '编辑中',
  'Retry': '重试',
  'Loading the structure editor (Indigo WASM)…': '正在加载结构编辑器（Indigo WASM）…',
  'Saving…': '保存中…',
  'Save structure': '保存结构',
  'Close (Esc)': '关闭（Esc）',
  'You have unsaved changes to this structure.': '此结构有未保存的更改。',
  'Keep draft': '保留草稿',
  // Same value as `deck.ts` on purpose: the merged catalog must not flip this
  // label depending on which area is spread last.
  'Discard': '丢弃',

  // StructureEditorDialog · errors
  'The pasted structure could not be loaded into the editor.': '粘贴的结构无法加载到编辑器中。',
  'The structure editor bundle could not be downloaded.': '无法下载结构编辑器资源包。',
  'The editor is still starting —try again in a moment.': '编辑器仍在启动——请稍后重试。',
  'No participant is focused, so there is nothing to attach this structure to.': '未聚焦参与者，无法附加此结构。',
  'The structure was not saved ({actor}). Your draft is kept; retry when the service is back.': '结构未保存（{actor}）。草稿已保留；服务恢复后请重试。',

  // editorSlot (host)
  'No entry loaded — close the editor and pick a card.': '未加载条目——请关闭编辑器并选择一张卡片。',
  'Parsing pasted structure…': '正在解析粘贴的结构…',
  'Recognize a source crop': '识别来源裁图',
  'Recognize': '识别',

  // PreviewPane (left-hand server depiction)
  'Current structure in the database': '数据库中的当前结构',
  'In the card': '卡片中',
  'no SMILES': '无 SMILES',
  'Rendering the stored structure…': '正在渲染已存储的结构…',
  'The stored structure could not be rendered.': '无法渲染已存储的结构。',
  'Server depiction of the stored structure': '服务器渲染的已存储结构',
  'No stored structure to compare against.': '没有可对比的已存储结构。',

  // useKetcherMount
  'This participant has no structure yet — paste a molfile or SMILES to start one.': '该参与者尚无结构——粘贴 molfile 或 SMILES 以开始绘制。',
  'The editor container is not mounted.': '编辑器容器未挂载。',
  'The structure editor failed to start.': '结构编辑器启动失败。',
  'The structure editor could not be loaded.': '无法加载结构编辑器。',

  // structureEdit / loadCandidate (EditorError messages)
  'The editor returned an empty structure — draw or paste a molecule first.': '编辑器返回了空结构——请先绘制或粘贴一个分子。',
  'The editor returned a V2000 molfile. Save again after reopening the structure editor.': '编辑器返回了 V2000 molfile。请重新打开结构编辑器后再保存。',
  'No participant is focused — choose a participant before editing its structure.': '未聚焦参与者——请先选择参与者再编辑其结构。',
  'The structure service returned no structure for this molfile.': '化学服务未返回此 molfile 的结构。',
  'Cite at least one evidence entry for the edited structure before saving.': '保存前请为编辑后的结构引用至少一条证据。',
  '{n} lines of V3000 molfile': '{n} 行 V3000 molfile',
  'unresolved structure': '未解析的结构',
  'The structure service returned no structure.': '化学服务未返回结构。',
  'The structure service returned a candidate without a molblock or SMILES — nothing to edit.': '化学服务返回的候选不含 molblock 或 SMILES——无可编辑内容。',
}

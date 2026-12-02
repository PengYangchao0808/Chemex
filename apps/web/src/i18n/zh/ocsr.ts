import type { Dictionary } from './types'

/** Chinese UI text for the OCSR (image recognition) candidate panel; keys are the English source strings. */
export const Ocsr: Dictionary = {
  'Recognizing structure…': '正在识别结构…',
  'Back to editor': '返回编辑器',
  'OCSR error': 'OCSR 错误',
  'Recognition failed': '识别失败',
  'The reaction is unchanged. Adjust the selection or return to the editor — nothing was saved.': '反应未更改。可调整选区或返回编辑器——未保存任何内容。',
  'Try again': '重试',
  'No candidate yet. Paste a screenshot or select a box on the crop.': '尚无候选。请粘贴截图或在裁图上框选区域。',
  'OCSR candidate': 'OCSR 候选',
  'STUB RESULT — no real model was run. This structure is a deterministic placeholder; do not treat it as a recognition result.': '占位结果——未运行真实模型。此结构是确定性占位符，请勿视为识别结果。',
  'Source crop': '来源裁图',
  'Source image': '来源图像',
  'No image attached': '未附加图像',
  'Candidate': '候选',
  'No structure returned': '未返回结构',
  'Provider': '提供方',
  'Confidence': '置信度',
  'not reported': '未报告',
  'Coordinates': '坐标',
  'Input SHA-256': '输入 SHA-256',
  'Warnings ({n})': '警告（{n}）',
  'None': '无',
  'Load into editor': '加载到编辑器',
  'Loading only puts the candidate into the editor. Nothing is saved until a reviewer saves the structure, so the reaction version does not change.': '加载只会将候选放入编辑器。审核者保存结构前不会写入任何内容，反应版本不会改变。',
}

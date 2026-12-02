import type { Dictionary } from './types'

/** Chinese UI text for the depiction preview; keys are the English source strings. */
export const Depiction: Dictionary = {
  'structure depiction': '结构图',
  'no depiction result and no render fallback was provided': '无结构图结果，且未提供渲染回退',
  'server render returned no usable SVG': '服务器渲染未返回可用的 SVG',
  'server render failed: {reason}': '服务器结构图渲染失败：{reason}',
  'depiction cannot be drawn in this browser': '此浏览器无法绘制结构图',
  'depiction unavailable': '结构图不可用',
}

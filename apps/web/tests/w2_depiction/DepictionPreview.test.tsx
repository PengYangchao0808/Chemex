/**
 * W2-A gate: DepictionPreview shows the server's SVG and falls back to
 * `POST /api/v2/chem/render` exactly once when it cannot.
 *
 * The test lives under `apps/web/tests/**` because vitest only scans that tree
 * (see `vite.config.ts` → `test.include`).
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { DataAdapter } from '../../../../contracts/v2/api'
import type { RenderRequest, RenderResult } from '../../../../contracts/v2/model'
import { DepictionPreview, isUsableSvg } from '../../src/depiction/DepictionPreview'

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><line x1="0" y1="0" x2="9" y2="9" stroke="currentColor"/></svg>'
const FALLBACK_SVG = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="4" fill="currentColor"/></svg>'

function makeRequest(): RenderRequest {
  return {
    project_id: 'proj-1',
    paper_id: 'paper-1',
    structure: {
      canonical_smiles: 'CCO',
      molblock_v3000: null,
      coordinate_origin: 'generated',
      source_crop_id: null,
      depiction: {
        basis: 'generated',
        template_id: null,
        template_revision: null,
        aligned_molblock_v3000: null,
        rotate_quarters: 0,
        flip_x: false,
        flip_y: false,
      },
    },
    alignment: null,
    width: 320,
    height: 240,
  }
}

function makeResult(svg: string): RenderResult {
  return {
    svg,
    depiction: {
      basis: 'native',
      template_id: null,
      template_revision: null,
      aligned_molblock_v3000: null,
      rotate_quarters: 0,
      flip_x: false,
      flip_y: false,
    },
    alignment: 'native',
    matched_atoms: [],
  }
}

function makeAdapter(svg: string = FALLBACK_SVG) {
  const renderMock = vi.fn(async () => makeResult(svg))
  const adapter: Pick<DataAdapter, 'render'> = { render: renderMock }
  return { adapter, renderMock }
}

describe('isUsableSvg', () => {
  it('accepts a plain SVG document', () => {
    expect(isUsableSvg(SVG)).toBe(true)
  })

  it('rejects empty, non-SVG and active-content markup', () => {
    expect(isUsableSvg(null)).toBe(false)
    expect(isUsableSvg('')).toBe(false)
    expect(isUsableSvg('<html><body>nope</body></html>')).toBe(false)
    expect(isUsableSvg('<svg><script>alert(1)</script></svg>')).toBe(false)
    expect(isUsableSvg('<svg><foreignObject/></svg>')).toBe(false)
  })
})

describe('DepictionPreview', () => {
  it('draws the inline RenderResult without calling the server', () => {
    const { adapter, renderMock } = makeAdapter()
    render(<DepictionPreview result={makeResult(SVG)} fallback={{ adapter, request: makeRequest() }} />)
    const image = screen.getByTestId('depiction-svg')
    expect(image).toHaveAttribute('data-fallback', 'false')
    expect(image).toHaveAttribute('data-basis', 'native')
    expect(image.getAttribute('src')).toContain('data:image/svg+xml')
    expect(renderMock).not.toHaveBeenCalled()
  })

  it('falls back to /chem/render when there is no inline result', async () => {
    const { adapter, renderMock } = makeAdapter()
    render(<DepictionPreview result={null} fallback={{ adapter, request: makeRequest() }} />)
    await waitFor(() => expect(screen.getByTestId('depiction-svg')).toBeInTheDocument())
    expect(renderMock).toHaveBeenCalledTimes(1)
    expect(renderMock).toHaveBeenCalledWith(makeRequest())
    expect(screen.getByTestId('depiction-svg')).toHaveAttribute('data-fallback', 'true')
  })

  it('falls back when the inline payload is not a usable SVG', async () => {
    const { adapter, renderMock } = makeAdapter()
    render(
      <DepictionPreview
        result={makeResult('<svg><script>alert(1)</script></svg>')}
        fallback={{ adapter, request: makeRequest() }}
      />,
    )
    await waitFor(() => expect(screen.getByTestId('depiction-svg')).toBeInTheDocument())
    expect(renderMock).toHaveBeenCalledTimes(1)
  })

  it('re-asks the server once when the browser cannot draw the inline SVG', async () => {
    const { adapter, renderMock } = makeAdapter()
    render(<DepictionPreview result={makeResult(SVG)} fallback={{ adapter, request: makeRequest() }} />)
    fireEvent.error(screen.getByTestId('depiction-svg'))
    await waitFor(() => expect(renderMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByTestId('depiction-svg')).toHaveAttribute('data-fallback', 'true'))
  })

  it('shows the failure verbatim when the server render rejects', async () => {
    const renderMock = vi.fn(async () => {
      throw new Error('network down')
    })
    const adapter: Pick<DataAdapter, 'render'> = { render: renderMock }
    render(<DepictionPreview result={null} fallback={{ adapter, request: makeRequest() }} />)
    await waitFor(() => expect(screen.getByTestId('depiction-error')).toBeInTheDocument())
    expect(screen.getByRole('alert')).toHaveTextContent('network down')
  })

  it('refuses a server SVG carrying active content', async () => {
    const { adapter } = makeAdapter('<svg><script>alert(1)</script></svg>')
    render(<DepictionPreview result={null} fallback={{ adapter, request: makeRequest() }} />)
    await waitFor(() => expect(screen.getByTestId('depiction-error')).toBeInTheDocument())
    expect(screen.getByRole('alert')).toHaveTextContent('no usable SVG')
  })

  it('reports a missing result and missing fallback instead of rendering nothing', () => {
    render(<DepictionPreview result={null} />)
    expect(screen.getByTestId('depiction-error')).toHaveTextContent('no render fallback')
  })
})

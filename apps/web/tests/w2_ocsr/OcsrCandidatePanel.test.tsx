/**
 * OCSR candidate panel (W2-D): provenance is visible, stubs are loud, and the
 * component never talks to the network.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { StructureCandidate } from '../../../../contracts/v2/model'
import { OcsrCandidatePanel, STUB_WARNING } from '../../src/ocsr/OcsrCandidatePanel'

const MOLBLOCK = 'M  V30 BEGIN CTAB\nM  V30 COUNTS 2 1 0 0 0\nM  V30 END CTAB\nM  END\n'

function candidate(overrides: Partial<StructureCandidate> = {}): StructureCandidate {
  return {
    structure: {
      canonical_smiles: 'CCO',
      molblock_v3000: MOLBLOCK,
      coordinate_origin: 'ocsr',
      source_crop_id: 'crop-1',
      depiction: {
        basis: 'native',
        template_id: null,
        template_revision: null,
        aligned_molblock_v3000: null,
        rotate_quarters: 0,
        flip_x: false,
        flip_y: false,
      },
    },
    provider: 'molscribe',
    input_sha256: 'a'.repeat(64),
    confidence: 0.87,
    warnings: ['ocsr_input: crop'],
    ...overrides,
  }
}

describe('OcsrCandidatePanel', () => {
  it('shows the source pixels and the candidate side by side with provenance', () => {
    render(
      <OcsrCandidatePanel
        candidate={candidate()}
        imageSrc="data:image/png;base64,AAAA"
        loadCandidate={vi.fn()}
        onBackToEditor={vi.fn()}
      />,
    )

    expect(screen.getByTestId('ocsr-panel')).toHaveAttribute('data-state', 'candidate')
    expect(screen.getByTestId('ocsr-source').querySelector('img')).toHaveAttribute(
      'src',
      'data:image/png;base64,AAAA',
    )
    expect(screen.getByTestId('ocsr-candidate')).toBeInTheDocument()
    expect(screen.getByTestId('ocsr-provider')).toHaveTextContent('molscribe')
    expect(screen.getByTestId('ocsr-confidence')).toHaveTextContent('87%')
    expect(screen.getByTestId('ocsr-coordinate-origin')).toHaveTextContent('ocsr')
    expect(screen.getByTestId('ocsr-input-sha256')).toHaveTextContent('a'.repeat(64))
    expect(screen.getByTestId('ocsr-warnings')).toHaveTextContent('ocsr_input: crop')
    // a real candidate has no stub banner
    expect(screen.queryByTestId('ocsr-stub-warning')).not.toBeInTheDocument()
  })

  it('renders the injected depiction when the host provides one', () => {
    render(
      <OcsrCandidatePanel
        candidate={candidate()}
        candidateSvg='<svg data-testid="mol-svg"><circle r="4" /></svg>'
        loadCandidate={vi.fn()}
      />,
    )
    expect(screen.getByTestId('ocsr-candidate-svg').querySelector('svg')).toBeInTheDocument()
    expect(screen.queryByTestId('ocsr-molblock')).not.toBeInTheDocument()
  })

  it('falls back to the V3000 block when no depiction was rendered', () => {
    render(<OcsrCandidatePanel candidate={candidate()} loadCandidate={vi.fn()} />)
    expect(screen.getByTestId('ocsr-molblock')).toHaveTextContent('V30 BEGIN CTAB')
  })

  it('marks a stub candidate loudly and still lists every warning', () => {
    render(
      <OcsrCandidatePanel
        candidate={candidate({
          provider: 'rdkit',
          confidence: null,
          warnings: [STUB_WARNING, 'no model inference was performed', 'molscribe_unavailable: no checkpoint'],
        })}
        loadCandidate={vi.fn()}
      />,
    )

    const banner = screen.getByTestId('ocsr-stub-warning')
    expect(banner).toHaveTextContent('STUB RESULT')
    expect(banner).toHaveAttribute('role', 'alert')
    expect(screen.getByTestId('ocsr-warnings')).toHaveTextContent('molscribe_unavailable: no checkpoint')
    expect(screen.getByTestId('ocsr-confidence')).toHaveTextContent('not reported')
  })

  it('hands the molblock to the injected loadCandidate and never fetches', () => {
    const loadCandidate = vi.fn()
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    render(<OcsrCandidatePanel candidate={candidate()} loadCandidate={loadCandidate} />)

    fireEvent.click(screen.getByTestId('ocsr-load'))

    expect(loadCandidate).toHaveBeenCalledTimes(1)
    expect(loadCandidate).toHaveBeenCalledWith(MOLBLOCK)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('disables loading when the candidate carries no structure', () => {
    const loadCandidate = vi.fn()
    render(
      <OcsrCandidatePanel
        candidate={candidate({
          structure: { ...candidate().structure, molblock_v3000: null },
        })}
        loadCandidate={loadCandidate}
      />,
    )

    const button = screen.getByTestId('ocsr-load')
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(loadCandidate).not.toHaveBeenCalled()
  })

  it('shows a structured failure and a way back to the editor', () => {
    const back = vi.fn()
    const retry = vi.fn()
    render(
      <OcsrCandidatePanel
        candidate={null}
        failure={{ code: 'invalid_payload', message: 'blank_image: the selected region contains no drawing' }}
        loadCandidate={vi.fn()}
        onBackToEditor={back}
        onRetry={retry}
      />,
    )

    expect(screen.getByTestId('ocsr-panel')).toHaveAttribute('data-state', 'error')
    expect(screen.getByTestId('ocsr-error-code')).toHaveTextContent('invalid_payload')
    expect(screen.getByTestId('ocsr-error-message')).toHaveTextContent('blank_image')
    expect(screen.getByTestId('ocsr-panel')).toHaveTextContent('The reaction is unchanged')

    fireEvent.click(screen.getByTestId('ocsr-retry'))
    expect(retry).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('ocsr-back'))
    expect(back).toHaveBeenCalledTimes(1)
  })

  it('shows progress while recognition runs', () => {
    render(<OcsrCandidatePanel candidate={null} pending loadCandidate={vi.fn()} />)
    expect(screen.getByTestId('ocsr-panel')).toHaveAttribute('data-state', 'pending')
    expect(screen.getByTestId('ocsr-pending')).toHaveTextContent('Recognizing')
  })

  it('shows an empty state before anything was selected', () => {
    render(<OcsrCandidatePanel candidate={null} loadCandidate={vi.fn()} onBackToEditor={vi.fn()} />)
    expect(screen.getByTestId('ocsr-panel')).toHaveAttribute('data-state', 'empty')
    expect(screen.getByTestId('ocsr-empty')).toBeInTheDocument()
  })
})

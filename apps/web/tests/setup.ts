import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

// Vitest does not auto-clean like Jest's default environment: unmount every
// rendered tree between tests so portals/listeners cannot leak across cases.
afterEach(() => {
  cleanup()
})

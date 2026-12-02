import { Catalog } from './catalog'
import { Clipboard } from './clipboard'
import { Collaboration } from './collaboration'
import { Deck } from './deck'
import { Depiction } from './depiction'
import { Editor } from './editor'
import { Evidence } from './evidence'
import { Ocsr } from './ocsr'
import { Shell } from './shell'
import type { Dictionary } from './types'

/** Every area dictionary merged; later areas never shadow earlier ones on purpose. */
const merged: Dictionary = {
  ...Shell,
  ...Catalog,
  ...Deck,
  ...Evidence,
  ...Editor,
  ...Collaboration,
  ...Ocsr,
  ...Depiction,
  ...Clipboard,
}
export default merged